import type { AgentEvent, Approval, FileReference, Session, Task } from './api'

export interface ContextUsage { usedTokens?: number; maxTokens?: number; estimated?: boolean }
export interface Tokens { input?: number; output?: number; cacheRead?: number; cacheWrite?: number; total?: number }
export interface Usage {
  turn?: Tokens; session?: Tokens; cost?: { amount: number; currency: string; estimated: boolean; scope: 'turn' | 'session' }
  rateLimits?: { label?: string; usedPercent?: number; resetsAt?: string }[]
}
interface RowBase { seq: number; time: string; taskId: string | null }
export type Row = RowBase & (
  { type: 'user'; text: string; refs: { title?: string; path?: string; collection?: string; id?: string }[]; attachments: { name: string }[] }
  | { type: 'assistant' | 'summary'; text: string; final: boolean }
  | { type: 'tool'; label: string; status?: string; args?: unknown; result?: unknown; failed?: boolean; resource?: FileReference }
  | { type: 'approval'; request: Omit<Approval, 'taskId'>; outcome?: string }
  | { type: 'file'; path: string; operation?: string; resource?: FileReference; diff?: string }
  | { type: 'notice'; label: string; text?: string }
  | { type: 'role-context'; instructions: 'initial-user-message' | 'none'; skills: string[] }
  | { type: 'task'; task: Task }
)

export function timeline(events: AgentEvent[]) {
  const rows: Row[] = []
  const offsets = new Map<string, number>()
  const latestMessage = new Map<string, { index: number; anonymous: boolean }>()
  const tasks = new Map<string, Task>()
  const inputs = new Map<string, Extract<Row, { type: 'user' }>>()
  const taskUsage = new Map<string, Usage>()
  let session: Pick<Session, 'status' | 'connected' | 'activeTaskId'> | undefined
  let context: ContextUsage | undefined
  let usage: Usage | undefined
  let queue: { id?: string; text: string }[] | undefined
  function set(key: string, row: Row, i: number | undefined) {
    if (i === undefined) { offsets.set(key, rows.length); rows.push(row) }
    else rows[i] = row
  }
  for (const event of events) {
    const { kind, data, seq, time, taskId } = event
    const base = { seq, time, taskId }
    if (kind === 'session.state') { session = data as unknown as NonNullable<typeof session>; continue }
    if (kind === 'context.update') { context = { ...context, ...data }; continue }
    if (kind === 'usage.update') {
      const value = data as Usage
      usage = { ...usage, ...value }
      if (taskId) taskUsage.set(taskId, { ...taskUsage.get(taskId), ...value })
      continue
    }
    if (kind === 'queue.update') { if (Array.isArray(data.items)) queue = data.items as typeof queue; continue }
    if (kind === 'role.context') {
      rows.push({ ...base, type: 'role-context', instructions: data.instructionMode === 'initial-user-message' ? data.instructionMode : 'none',
        skills: Array.isArray(data.transmittedSkills) ? data.transmittedSkills.filter(item => typeof item === 'string') : [] })
      continue
    }
    if (kind === 'task.started' || kind === 'task.finished') {
      const task = data as unknown as Task
      tasks.set(task.id, task)
      if (kind === 'task.finished') rows.push({ ...base, type: 'task', task })
      continue
    }
    if (kind === 'message.user') {
      const row: Extract<Row, { type: 'user' }> = { ...base, type: 'user', text: String(data.text ?? ''), refs: Array.isArray(data.resourceRefs) ? data.resourceRefs as Extract<Row, { type: 'user' }>['refs'] : [],
        attachments: Array.isArray(data.attachments) ? data.attachments as { name: string }[] : [] }
      rows.push(row)
      if (taskId) inputs.set(taskId, row)
      continue
    }
    if (kind === 'message.start' || kind === 'text.delta' || kind === 'message.end' || kind === 'reasoning.delta' || kind === 'reasoning.summary') {
      if (data.role !== undefined && data.role !== 'assistant') continue
      const type = kind.startsWith('reasoning.') ? 'summary' : 'assistant'
      const channel = `${taskId}:${type}`
      const key = data.messageId === undefined ? undefined : `${channel}:${String(data.messageId)}`
      const pending = latestMessage.get(channel)
      let i = key === undefined ? undefined : offsets.get(key)
      if (i === undefined && kind !== 'message.start' && pending && (key === undefined || pending.anonymous)) i = pending.index
      const old = i === undefined ? undefined : rows[i]
      const text = old?.type === type ? old.text : ''
      const final = kind === 'message.end' || kind === 'reasoning.summary'
      const value = typeof data.text === 'string' ? data.text : undefined
      const offset = i ?? rows.length
      set(key ?? `${channel}:${seq}`, { ...(old ?? base), type, text: value === undefined ? text : final ? value : text + value, final }, i)
      if (key !== undefined) offsets.set(key, offset)
      if (final) {
        if (pending?.index === offset) latestMessage.delete(channel)
      } else latestMessage.set(channel, { index: offset, anonymous: key === undefined && (i === undefined || pending?.anonymous === true) })
      continue
    }
    if (kind === 'tool.start' || kind === 'tool.update' || kind === 'tool.end') {
      const key = `tool:${taskId}:${String(data.toolCallId ?? seq)}`
      const i = offsets.get(key)
      const old = i === undefined ? undefined : rows[i]
      const tool = old?.type === 'tool' ? old : undefined
      set(key, { ...(tool ?? base), type: 'tool', label: String(data.title ?? data.name ?? tool?.label ?? '工具'),
        status: (data.status as string | undefined) ?? tool?.status, args: data.arguments ?? tool?.args, result: data.result ?? tool?.result,
        failed: (data.isError as boolean | undefined) ?? tool?.failed, resource: (data.resource as FileReference | undefined) ?? tool?.resource }, i)
      continue
    }
    if (kind === 'approval.request') { set(`approval:${String(data.requestId)}`, { ...base, type: 'approval', request: data as unknown as Omit<Approval, 'taskId'> }, undefined); continue }
    if (kind === 'approval.resolved') {
      const i = offsets.get(`approval:${String(data.requestId)}`)
      const old = i === undefined ? undefined : rows[i]
      if (i !== undefined && old?.type === 'approval') rows[i] = { ...old, outcome: String(data.outcome ?? '已处理') }
      continue
    }
    if (kind === 'file.change') { rows.push({ ...base, type: 'file', path: String(data.path ?? '文件'), operation: data.operation as string | undefined,
      resource: data.resource as FileReference | undefined, diff: typeof data.diff === 'string' ? data.diff : undefined }); continue }
    if (kind === 'notice' || kind === 'compaction.start' || kind === 'compaction.end') rows.push({ ...base, type: 'notice',
      label: kind === 'notice' ? '通知' : kind === 'compaction.start' ? '开始上下文压缩' : '上下文压缩结束',
      text: typeof data.text === 'string' ? data.text : typeof data.message === 'string' ? data.message : undefined })
  }
  return { rows, session, tasks, inputs, context, usage, taskUsage, queue }
}
