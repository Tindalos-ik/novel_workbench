import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowDown, Copy, Download, FileText, GitBranch, Send, Settings2, Square } from 'lucide-react'
import { explain } from '../../shared/api'
import { Modal, usePrompt } from '../../shared/Prompts'
import type { Collection } from '../../shared/workbench'
import { RoleSnapshotView } from '../roles/RoleSnapshotView'
import { RoleIcon, roleModelInfo } from '../roles/RoleSelector'
import { agent, configKey, isActive, providerName, providersKey, sessionKey, sessionsKey, statusLabels } from './api'
import type { Approval, Attachment, FileReference, Input, NativeState, ResourceRef, Session, Task } from './api'
import { Composer, InstructionsEditor, attachment, emptyDraft } from './Composer'
import type { Draft } from './Composer'
import { useAgentHistory } from './history'
import { AgentMarkdown } from './Markdown'
import { ConfigEditor, isModelField } from './Settings'
import { SessionStatus } from './Sidebar'
import { timeline } from './timeline'
import type { Row } from './timeline'
import { AgentUsage, TokenCounts } from './Usage'

const taskLabels = { ...statusLabels, completed: '已完成', cancelled: '已取消' }
const taskFinished = (task?: Task) => task && ['completed', 'failed', 'cancelled'].includes(task.status)

function ApprovalForm({ approval, project, sid, open }: { approval: Approval; project: string; sid: string; open: (ref: FileReference) => void }) {
  const [clock, setClock] = useState(Date.now)
  const expires = approval.expiresAt ? Date.parse(approval.expiresAt) : NaN
  useEffect(() => {
    if (!Number.isFinite(expires)) return
    const timer = setTimeout(() => setClock(Date.now()), Math.max(0, expires - Date.now()))
    return () => clearTimeout(timer)
  }, [expires])
  const choice = useMutation({ mutationFn: (optionId: string) => agent.approve(project, sid, approval.requestId, optionId) })
  return <div className="agent-approval">
    <strong>等待原生审批</strong><p>{approval.description}</p>
    {approval.resource && <button type="button" className="agent-link" onClick={() => open(approval.resource!)}>{approval.resource.path}</button>}
    <div className="agent-toolbar">{approval.options.map(option => <button type="button" key={option.id}
      disabled={choice.isPending || choice.isSuccess || expires <= clock} onClick={() => choice.mutate(option.id)}>{option.label}</button>)}</div>
    {expires <= clock ? <p className="muted">审批已过期</p> : approval.expiresAt && <small>截止 {new Date(approval.expiresAt).toLocaleTimeString()}</small>}
    {choice.isSuccess && <p role="status">已提交选择…</p>}
    {choice.isError && <p role="alert" className="error-text">{explain(choice.error)}</p>}
  </div>
}

function RawResult({ label, value }: { label: string; value: unknown }) {
  return value === undefined || value === null ? null : <><h4>{label}</h4><pre>{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre></>
}

export function AgentChat({ session, onSession, openSession, openDocument, draftCache, inspect, openWorkflow, openRole }: {
  session: Session; onSession: (next: Session) => void; openSession: (next: Session) => void; openDocument: (collection: Collection, id: string) => void; draftCache: Map<string, Draft>
  inspect?: boolean; openWorkflow?: (id: string) => void; openRole?: (id: string, title: string) => void
}) {
  const { id: sid, projectId: project, roleSnapshot } = session
  const workflowOwned = inspect || session.source === 'workflow'
  const [draft, setDraft] = useState(() => draftCache.get(sid) ?? emptyDraft)
  const [error, setError] = useState('')
  const [feedback, setFeedback] = useState('')
  const [dialog, setDialog] = useState<'config' | 'instructions' | 'role' | null>(null)
  const [posted, setPosted] = useState<string>()
  const [anchored, setAnchored] = useState(true)
  const client = useQueryClient()
  const ask = usePrompt()
  const history = useAgentHistory(project, sid)
  const view = useMemo(() => timeline(history.events), [history.events])
  const inProgress = isActive(session.status) || (!!posted && !taskFinished(view.tasks.get(posted)))
  const provider = useQuery({ queryKey: providersKey, queryFn: ({ signal }) => agent.providers(signal), retry: false }).data?.find(p => p.id === session.provider)
  const native = useQuery({ queryKey: ['agent', project, sid, 'native', session.status, session.activeTaskId, session.connected],
    retry: false, enabled: !!provider?.adapterAvailable, queryFn: async () => (await agent.action<NativeState>(project, sid, 'state')).result, staleTime: 3000 }).data
  const config = useQuery({ queryKey: configKey(project, sid, 'session'), queryFn: ({ signal }) => agent.config(project, sid, 'session', signal), enabled: !roleSnapshot && !!provider?.adapterAvailable, retry: false }).data
  const models = useQuery({ queryKey: ['agent', project, 'models', session.provider, sid], queryFn: ({ signal }) => agent.models(project, session.provider, sid, signal), enabled: false, retry: false }).data?.models
  const modelKey = config?.fields.find(isModelField)?.id
  const configured = native?.modelId ?? (typeof native?.model === 'string' ? native.model : native?.model?.id)
  const roleValues = roleSnapshot ? roleModelInfo(roleSnapshot.effective, provider) : undefined
  const roleModel = configured ?? roleValues?.model
  const roleEffort = native?.thinkingLevel ?? roleValues?.effort
  const modelId = roleSnapshot ? roleModel : (modelKey ? config?.effective[modelKey] : undefined) ?? configured
  const currentModel = models?.find(model => model.id === modelId || `${model.provider}/${model.id}` === modelId)
    ?? (modelId === undefined ? models?.find(model => model.isDefault) : undefined)
  const images = provider?.capabilities.images === true && currentModel?.modalities?.includes('image') === true
  const capability = (id: 'fork' | 'compact' | 'queue' | 'steer') => (id !== 'fork' || !roleSnapshot) && provider?.capabilities[id] === true && native?.actions?.[id] === true
  const forkBefore = !workflowOwned && capability('fork') && native?.actions?.forkBefore === true && session.hasNativeSession && !inProgress && !session.archived
  const list = useRef<HTMLDivElement>(null)
  const pinned = useRef(true)
  const scrollAnchor = useRef<{ key?: string; top: number; height: number } | null>(null)
  const statusSeq = useRef(0)
  const latest = history.events.at(-1)?.seq

  useEffect(() => {
    if (latest === undefined || statusSeq.current >= latest) return
    statusSeq.current = latest
    const state = view.session
    if (!state || (session.status === state.status && session.connected === state.connected && session.activeTaskId === state.activeTaskId)) return
    onSession({ ...session, ...state })
    void client.invalidateQueries({ queryKey: sessionKey(project, sid), exact: true })
  }, [view.session, latest, client, onSession, project, sid, session])
  useLayoutEffect(() => {
    const box = list.current
    if (!box) return
    if (scrollAnchor.current) {
      const { key, top, height } = scrollAnchor.current
      scrollAnchor.current = null
      const next = key && box.querySelector<HTMLElement>(`[data-event-seq="${key}"]`)
      box.scrollTop += next ? next.getBoundingClientRect().top - top : box.scrollHeight - height
    } else if (pinned.current) box.scrollTop = box.scrollHeight
  }, [view.rows])

  const showError = useCallback((failure: unknown) => setError(explain(failure)), [])
  const openRef = useCallback((ref: ResourceRef) => openDocument(ref.collection, ref.id), [openDocument])
  function saveDraft(value: Draft) { setDraft(value); draftCache.set(sid, value) }
  function jump() {
    pinned.current = true; setAnchored(true)
    if (list.current) list.current.scrollTop = list.current.scrollHeight
  }
  const invalidate = () => {
    void client.invalidateQueries({ queryKey: sessionKey(project, sid), exact: true })
    void client.invalidateQueries({ queryKey: sessionsKey(project) })
  }
  const control = useMutation({ mutationFn: (op: 'stop' | 'close' | 'resume') => agent.control(project, sid, op),
    onSuccess: next => { onSession(next); invalidate() }, onMutate: () => { setError(''); setFeedback('') }, onError: showError })
  const send = useMutation({ mutationFn: async (input: Draft) => {
    const files: Attachment[] = await Promise.all(input.files.map(attachment))
    const body: Input = { text: input.text, resourceRefs: input.refs.map(({ collection, id }) => ({ collection, id })), attachments: files }
    return agent.message(project, sid, body)
  }, onMutate: () => { setError(''); setFeedback('') }, onSuccess: task => {
    saveDraft(emptyDraft); setPosted(task.id); jump(); invalidate()
  }, onError: showError })
  const action = useMutation({ mutationFn: async (op: { kind: 'compact' | 'queue' | 'steer' | 'fork'; text?: string; before?: string; regenerate?: boolean }) => {
    if (op.kind === 'fork') {
      const { result } = await agent.action<Session>(project, sid, 'fork', op.before ? { beforeTaskId: op.before } : {})
      if (op.text !== undefined) draftCache.set(result.id, { ...emptyDraft, text: op.text })
      if (op.regenerate && op.text !== undefined) {
        try { await agent.message(project, result.id, { text: op.text }); draftCache.delete(result.id) }
        catch (failure) { throw new Error(`分支已创建，发送失败：${explain(failure)}`) }
      }
      openSession(result)
      return
    }
    const { result } = await agent.action<{ skipped?: boolean } | null>(project, sid, op.kind, op.text === undefined ? {} : { text: op.text })
    if (op.kind === 'compact') setFeedback(result?.skipped ? '当前会话较短，无需压缩。' : '上下文压缩完成。')
    else { saveDraft(emptyDraft); setFeedback(op.kind === 'queue' ? '已加入队列。' : '已追加到当前轮。') }
  }, onMutate: () => { setError(''); setFeedback('') }, onSettled: invalidate, onError: showError })
  const download = useMutation({ mutationFn: () => agent.export(project, sid), onError: showError, onSuccess: data => {
    const url = URL.createObjectURL(new Blob([data], { type: 'text/markdown;charset=utf-8' }))
    const link = document.createElement('a'); link.href = url; link.download = `${session.title.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')}.md`; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } })
  const busy = send.isPending || action.isPending || control.isPending
  const filesAllowed = images || !draft.files.some(file => file.mimeType.startsWith('image/'))
  const hasInput = !!(draft.text.trim() || draft.refs.length || draft.files.length)
  const onlyText = !!draft.text.trim() && !draft.refs.length && !draft.files.length
  const approvals = Array.from(history.approvals.values())
  const currentTasks = view.tasks
  const editableTask = (taskId: string | null) => !!taskId && taskFinished(currentTasks.get(taskId))
  function draftForBranch(row: Extract<Row, { type: 'user' }>, regenerate: boolean) {
    void ask(regenerate ? { title: '从此处再生成？', description: '从这条消息之前创建新分支并重新发送。', action: '创建分支并发送' }
      : { title: '编辑历史消息', description: '从这条消息之前创建新分支，原会话保持不变。', field: { label: '新分支中的输入', initial: row.text }, action: '创建分支' }).then(answer => {
      if (answer) action.mutate({ kind: 'fork', before: row.taskId!, text: typeof answer === 'string' ? answer : row.text, regenerate })
    })
  }
  function rememberAnchor() {
    const box = list.current
    if (!box) return
    const viewport = box.getBoundingClientRect()
    const first = Array.from(box.querySelectorAll<HTMLElement>('[data-event-seq]')).find(el => el.getBoundingClientRect().bottom > viewport.top)
    scrollAnchor.current = { key: first?.dataset.eventSeq, top: first?.getBoundingClientRect().top ?? 0, height: box.scrollHeight }
  }
  function copy(text: string) {
    void navigator.clipboard.writeText(text).then(() => setFeedback('已复制')).catch(showError)
  }
  function fileLink(ref?: FileReference) {
    if (!ref) return null
    return <button type="button" className="agent-link" onClick={() => openRef(ref)}><FileText size={14} />{ref.path}{ref.line ? `:${ref.line}` : ''}</button>
  }
  function renderRow(row: Row) {
    if (row.type === 'user') return <section className="agent-message agent-user" aria-label="用户消息">
      <header><strong>你</strong><time dateTime={row.time}>{new Date(row.time).toLocaleTimeString()}</time></header>
      <p className="agent-user-text">{row.text}</p>
      {!!row.refs.length && <ul className="agent-chips">{row.refs.map((ref, i) => <li key={i}>@ {ref.title ?? ref.path ?? '引用资源'}</li>)}</ul>}
      {!!row.attachments.length && <ul className="agent-chips">{row.attachments.map((file, i) => <li key={i}>{file.name}</li>)}</ul>}
      <div className="agent-toolbar"><button type="button" className="compact-button" onClick={() => copy(row.text)}><Copy size={13} /> 复制输入</button>
        {forkBefore && editableTask(row.taskId) && <><button type="button" className="compact-button" onClick={() => draftForBranch(row, false)}>在分支编辑</button>
          {!row.refs.length && !row.attachments.length && !!row.text.trim() && <button type="button" className="compact-button" onClick={() => draftForBranch(row, true)}>在分支再生成</button>}</>}</div>
    </section>
    if (row.type === 'assistant') return row.text ? <section className="agent-message" aria-label="Agent 回应">
      <header><strong>{providerName(session.provider)}</strong><time dateTime={row.time}>{new Date(row.time).toLocaleTimeString()}</time></header>
      <AgentMarkdown text={row.text} project={project} cwd={session.cwd} open={openRef} error={showError} />
      <button type="button" className="compact-button" onClick={() => copy(row.text)}><Copy size={13} /> 复制回应</button>
    </section> : null
    if (row.type === 'summary') return row.text && <details className="agent-trace"><summary>思考摘要</summary>
      <AgentMarkdown text={row.text} project={project} cwd={session.cwd} open={openRef} error={showError} /></details>
    if (row.type === 'tool') return <details className="agent-trace"><summary>工具 · {row.label}{row.failed ? ' · 失败' : row.status ? ` · ${row.status}` : ''}</summary>
      {fileLink(row.resource)}<RawResult label="参数" value={row.args} /><RawResult label="结果" value={row.result} /></details>
    if (row.type === 'approval') return <details className="agent-trace"><summary>审批 · {row.outcome ?? (history.approvals.has(row.request.requestId) ? '等待选择' : '已结束')}</summary>
      <p>{row.request.description}</p>{fileLink(row.request.resource)}</details>
    if (row.type === 'file') return <details className="agent-trace"><summary>文件记录 · {row.operation ?? '变化'} · {row.path}</summary>
      {fileLink(row.resource)}<RawResult label="变更" value={row.diff} /></details>
    if (row.type === 'task') {
      const data = row.taskId ? view.taskUsage.get(row.taskId) : undefined
      const input = view.inputs.get(row.task.id)
      const duration = row.task.startedAt && row.task.finishedAt ? Math.max(0, (Date.parse(row.task.finishedAt) - Date.parse(row.task.startedAt)) / 1000) : null
      return <details className="agent-trace"><summary>本轮{taskLabels[row.task.status]}{duration === null ? '' : ` · ${duration.toFixed(1)} 秒`}</summary>
        {row.task.error && <p className="error-text">{row.task.error}</p>}
        <TokenCounts title="本轮 Token" values={data?.turn} />
        {!workflowOwned && row.task.status === 'failed' && !inProgress && !session.archived && input?.type === 'user' && <button type="button" onClick={() => {
          saveDraft({ ...emptyDraft, text: input.text }); setFeedback('已填入上次输入，可直接编辑后发送。')
        }}>手动重试</button>}
      </details>
    }
    if (row.type === 'role-context') return <details className="agent-trace"><summary>角色上下文传递</summary>
      <p>{row.instructions === 'initial-user-message' ? '角色指令已随首条普通用户消息传递' : '未传递角色指令'}</p>
      <p>已传递的 Skills：{row.skills.join('、') || '无'}</p>
    </details>
    if (row.type === 'notice') return <details className="agent-trace"><summary>{row.label}</summary>{row.text && <p>{row.text}</p>}</details>
  }
  return <section className="agent-chat" aria-label="Agent 会话">
    <header className="agent-chat-heading">
      <div><h1>{session.title}</h1><div className="agent-chat-meta"><SessionStatus session={session} /><span>{providerName(session.provider)}</span><span>{session.connected ? '原生已连接' : '原生未连接'}</span>
        {session.archived && <span>已归档</span>}<span title={session.cwd}>{session.cwd}</span></div>
        <small className="muted">创建于 {new Date(session.createdAt).toLocaleString()} · 最近活动 {new Date(session.updatedAt).toLocaleString()}</small>
        {roleSnapshot && <div className="agent-chat-meta agent-role-meta">
          <RoleIcon role={roleSnapshot.role} />
          {openRole && !roleSnapshot.draft ? <button type="button" className="agent-link" aria-label={`查看角色定义：${roleSnapshot.role.name}`}
            onClick={() => openRole(roleSnapshot.role.id, roleSnapshot.role.name)}>{roleSnapshot.role.name}</button>
            : <strong>{roleSnapshot.role.name}</strong>}
          {session.roleTest && <span>角色测试 · {roleSnapshot.draft ? '未保存草稿' : '已保存角色'}</span>}
          <span>模型：{roleModel ?? 'Provider 默认（未报告）'}</span><span>思考强度：{roleEffort ?? 'Provider 默认（未报告）'}</span>
        </div>}
      </div>
      <div className="agent-toolbar">
        {roleSnapshot && <button type="button" className="compact-button" aria-label="角色配置快照" onClick={() => setDialog('role')}><FileText size={15} /> 角色配置快照</button>}
        {!workflowOwned && <>{!roleSnapshot && <button type="button" className="compact-button" aria-label="模型与思考" onClick={() => setDialog('config')} disabled={!provider?.adapterAvailable}><Settings2 size={15} /> {configured ?? '模型与思考'}{native?.thinkingLevel ? ` · ${native.thinkingLevel}` : ''}</button>}
        <button type="button" className="compact-button" onClick={() => setDialog('instructions')}><FileText size={15} /> 项目指令</button></>}
        {openWorkflow && session.workflow && <button type="button" className="compact-button" onClick={() => openWorkflow(session.workflow!.execution_id)}><GitBranch size={15} /> 打开来源运行</button>}
        <button type="button" className="compact-button" disabled={download.isPending} onClick={() => download.mutate()}><Download size={15} /> 导出 Markdown</button>
      </div>
      <AgentUsage context={view.context ?? native?.context} usage={view.usage ?? native?.usage} />
    </header>
    {error && <div className="workspace-error" role="alert">{error}<button type="button" className="compact-button" onClick={() => setError('')}>关闭提示</button></div>}
    {feedback && <p className="agent-feedback" role="status">{feedback}</p>}
    {history.connection === 'offline' && <div className="agent-feedback" role="status">会话事件流断开。 <button type="button" onClick={history.reload}>重新读取历史</button></div>}
    {history.error && <p role="alert" className="agent-feedback error-text">{history.error}</p>}
    <div ref={list} className="agent-transcript" role="region" aria-label="聊天与执行记录" tabIndex={0} onScroll={event => {
      const box = event.currentTarget
      const atEnd = box.scrollHeight - box.clientHeight - box.scrollTop < 48
      if (pinned.current !== atEnd) { pinned.current = atEnd; setAnchored(atEnd) }
    }}><div className="agent-thread-body">
      {history.hasEarlier && <button type="button" className="agent-more" disabled={history.loadingEarlier} onClick={() => void history.loadEarlier(rememberAnchor)}>加载更早记录</button>}
      {history.connection === 'loading' && <p role="status">正在读取会话历史…</p>}
      {history.connection !== 'loading' && !view.rows.length && <div className="agent-thread-empty"><strong>暂无消息</strong></div>}
      {view.rows.map(row => <div key={row.seq} data-event-seq={row.seq}>{renderRow(row)}</div>)}
      {inProgress && <p className="muted" role="status">{session.status === 'waiting_approval' ? '等待审批…' : '正在生成…'}</p>}
    </div></div>
    {!anchored && <button type="button" className="agent-scroll-end" onClick={jump}><ArrowDown size={15} /> 查看最新</button>}
    <div className="agent-bottom">
      {approvals.map(approval => <ApprovalForm key={approval.requestId} approval={approval} project={project} sid={sid} open={openRef} />)}
      {view.queue && view.queue.length > 0 && <details className="agent-detail"><summary>待发队列（{view.queue.length}）</summary><ol>{view.queue.map((item, i) => <li key={item.id ?? i}>{item.text}</li>)}</ol></details>}
      {!workflowOwned && <><div className="agent-toolbar agent-run-controls">
        {provider?.capabilities.interrupt && <button type="button" className="compact-button" disabled={!inProgress || control.isPending} onClick={() => control.mutate('stop')}><Square size={14} /> 停止任务</button>}
        <button type="button" className="compact-button" disabled={(!session.connected && !inProgress) || control.isPending} onClick={() => {
          void ask({ title: '关闭原生进程？', description: '停止当前进程，保留会话与聊天记录。', action: '关闭进程', danger: true }).then(ok => { if (ok) control.mutate('close') })
        }}>关闭进程</button>
        {provider?.capabilities.resume && <button type="button" className="compact-button" disabled={!session.hasNativeSession || session.connected || busy || inProgress || session.archived} onClick={() => control.mutate('resume')}>恢复会话</button>}
        {capability('fork') && <button type="button" className="compact-button" disabled={!session.hasNativeSession || busy || inProgress || session.archived} onClick={() => {
          void ask({ title: '创建分支？', description: '从当前进度复制一个新会话，原会话保持不变。', action: '创建分支' }).then(ok => { if (ok) action.mutate({ kind: 'fork' }) })
        }}><GitBranch size={14} /> 从当前分支</button>}
        {capability('compact') && <button type="button" className="compact-button" disabled={!session.hasNativeSession || busy || inProgress || session.archived} onClick={() => action.mutate({ kind: 'compact' })}>压缩上下文</button>}
      </div>
      {session.archived ? <p className="muted">会话已归档，取消归档后继续。</p> : <form onSubmit={event => {
        event.preventDefault()
        if (hasInput && provider?.available && !busy && !inProgress && filesAllowed) send.mutate(draft)
      }}>
        <Composer project={project} draft={draft} change={saveDraft} images={images} disabled={send.isPending || action.isPending}>
          {inProgress && capability('queue') && <button type="button" disabled={!onlyText || busy} onClick={() => action.mutate({ kind: 'queue', text: draft.text })}>原生排队</button>}
          {inProgress && capability('steer') && <button type="button" disabled={!onlyText || busy} onClick={() => action.mutate({ kind: 'steer', text: draft.text })}>追加到本轮</button>}
          <button type="submit" className="primary-button agent-send" disabled={!hasInput || !provider?.available || busy || inProgress || !filesAllowed}><Send size={14} /> 发送</button>
        </Composer>
        {provider && !provider.available && <p className="muted">当前 Agent 不可用，请在设置中检查。</p>}
      </form>}</>}
      {workflowOwned && <p className="muted">工作流会话 · 在运行页控制</p>}
    </div>
    {dialog === 'config' && provider && <Modal title="会话模型与其他设置" close={() => setDialog(null)}>
      <ConfigEditor project={project} provider={provider} scope="session" target={sid} liveFields={native?.fields} />
    </Modal>}
    {dialog === 'instructions' && <InstructionsEditor project={project} provider={session.provider} close={() => setDialog(null)} />}
    {dialog === 'role' && roleSnapshot && <Modal title="角色配置快照" close={() => setDialog(null)}
      description="会话创建时的配置">
      <RoleSnapshotView snapshot={roleSnapshot} />
    </Modal>}
  </section>
}
