import { request } from '../../shared/api'
import type { Collection } from '../../shared/workbench'
import type { RoleSnapshot } from '../roles/api'
import type { RoleSessionSource } from '../roles/launch'
import type { ContextUsage, Usage } from './timeline'

export type Value = string | number | boolean
export type Values = Record<string, Value>
export type Option = { value: string; label: string }
export interface Field {
  id: string; label: string; type: 'string' | 'select' | 'boolean' | 'integer' | 'number'
  options?: Option[]; default?: Value | null; apply?: 'immediate' | 'nextTurn' | 'restart' | 'newSession'; allowCustom?: boolean
  description?: string; advanced?: boolean; min?: number; max?: number
}
export interface Config { values: Values; effective: Values; fields: Field[]; sources: Record<string, string> }
export type Scope = 'global' | 'project' | 'session'
export interface Preferences { defaultProvider: string | null; effectiveDefaultProvider: string }
export interface Connection { status: 'ready' | 'unavailable' | 'failed'; checkedAt: string; detail?: string | null }
export interface Provider {
  id: string; available: boolean; path: string | null; version: string | null; probeStatus: string
  adapterAvailable: boolean; capabilities: Record<string, boolean>; fields: Field[]; connection?: Connection | null
}
export interface Model { id: string; label: string; provider?: string; efforts?: string[]; modalities?: string[]; isDefault?: boolean }
export const statusLabels = {
  idle: '空闲', starting: '启动中', ready: '就绪', running: '运行中', waiting_approval: '等待审批',
  cancelling: '取消中', failed: '失败', closed: '已关闭',
} as const
export type Status = keyof typeof statusLabels
export interface Session {
  id: string; projectId: string; provider: string; title: string; group: string; archived: boolean; cwd: string
  status: Status; connected: boolean; hasNativeSession: boolean; activeTaskId: string | null; createdAt: string; updatedAt: string
  source?: 'chat' | 'workflow'; workflow?: { workflow_id: string; execution_id: string; node_id: string; attempt_id: string }
  roleSnapshot?: RoleSnapshot | null; roleTest?: boolean
}
type SessionCreate = { title?: string; group?: string } & (
  | { provider: string; config?: Values; roleId?: never; roleDraft?: never }
  | RoleSessionSource
)
export interface Task {
  id: string; sessionId: string; status: Status | 'completed' | 'cancelled'; createdAt: string; startedAt: string | null; finishedAt: string | null; error: string | null
}
export interface AgentEvent { seq: number; sessionId: string; taskId: string | null; time: string; kind: string; data: Record<string, unknown> }
export interface ResourceRef { collection: Collection; id: string }
export interface AgentResource extends ResourceRef { title: string; kind: string; path: string; version: string }
export interface FileReference extends ResourceRef { path: string; line?: number }
export interface Approval { taskId: string | null; requestId: string; description: string; options: { id: string; label: string }[]; expiresAt?: string | null; resource?: FileReference }
export interface HistoryPage { events: AgentEvent[]; nextAfter: number; hasEarlier: boolean }
export interface LatestHistoryPage extends HistoryPage { asOfSeq: number; pendingApprovals: Approval[] }
export interface Attachment { name: string; mimeType: string; data: string }
export interface Input { text: string; resourceRefs?: ResourceRef[]; attachments?: Attachment[] }
export interface Instructions { path: string; text: string; version: string | null }
export type Action = 'state' | 'models' | 'configure' | 'compact' | 'fork' | 'queue' | 'steer'
export interface NativeState {
  fields?: Field[]; actions?: Record<string, boolean>; modelId?: string; model?: string | { id?: string; provider?: string }
  thinkingLevel?: string; context?: ContextUsage; usage?: Usage
}

const base = '/agents'
const enc = encodeURIComponent
const providerPath = (id: string) => `/providers/${enc(id)}`
const sessionPath = (id: string) => `/sessions/${enc(id)}`
const configPath = (id: string, scope: Scope) => scope === 'session' ? `${sessionPath(id)}/settings` : `/settings/${enc(id)}?scope=${scope}`
const query = (values: Record<string, string | number | boolean | undefined>) => {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) if (value !== undefined) params.set(key, String(value))
  return `${params.size ? '?' : ''}${params}`
}
function call<T>(path: string, project?: string, options: { method?: string; data?: object; signal?: AbortSignal; text?: boolean } = {}) {
  return request<T>(base + path, { project, agent: true, ...options })
}
const post = (data?: object) => ({ method: 'POST', data })
const put = (data: object) => ({ method: 'PUT', data })
export const providersKey = ['agent', 'providers'] as const
export const preferenceKey = (project?: string) => ['agent', 'preferences', project ?? null] as const
export const sessionsKey = (project: string) => ['agent', project, 'sessions'] as const
export const sessionKey = (project: string, sid: string) => ['agent', project, 'session', sid] as const
export const configKey = (project: string | undefined, id: string, scope: Scope) => ['agent', 'config', scope === 'global' ? null : project, scope, id] as const
export const agent = {
  providers: (signal?: AbortSignal) => call<Provider[]>('/providers', undefined, { signal }),
  preferences: (project?: string, signal?: AbortSignal) => call<Preferences>(`/preferences?scope=${project ? 'project' : 'global'}`, project, { signal }),
  savePreferences: (project: string | undefined, defaultProvider: string | null) => call<Preferences>(`/preferences?scope=${project ? 'project' : 'global'}`, project, put({ defaultProvider })),
  probe: (id: string) => call<Provider>(`${providerPath(id)}/probe`, undefined, post()),
  executable: (id: string, path: string | null) => call<Provider>(`${providerPath(id)}/executable`, undefined, put({ path })),
  connection: (id: string) => call<Connection>(`${providerPath(id)}/connection`, undefined, post()),
  models: (project: string, id: string, sessionId?: string, signal?: AbortSignal) => call<{ models: Model[] }>(`${providerPath(id)}/models${query({ session_id: sessionId })}`, project, { signal }),
  config: (project: string | undefined, id: string, scope: Scope, signal?: AbortSignal) => call<Config>(configPath(id, scope), scope === 'global' ? undefined : project, { signal }),
  saveConfig: (project: string | undefined, id: string, scope: Scope, values: Values) => call<Config>(configPath(id, scope), scope === 'global' ? undefined : project, put({ values })),
  sessions: (project: string, params: { q?: string; group?: string; archived: boolean; limit: number; offset: number }, signal?: AbortSignal) => call<Session[]>(`/sessions${query(params)}`, project, { signal }),
  session: (project: string, sid: string, signal?: AbortSignal) => call<Session>(sessionPath(sid), project, { signal }),
  create: (project: string, data: SessionCreate) => call<Session>('/sessions', project, post(data)),
  patch: (project: string, sid: string, data: { title?: string; group?: string; archived?: boolean }) => call<Session>(sessionPath(sid), project, { method: 'PATCH', data }),
  remove: (project: string, sid: string) => call<void>(sessionPath(sid), project, { method: 'DELETE' }),
  message: (project: string, sid: string, data: Input) => call<Task>(`${sessionPath(sid)}/messages`, project, post(data)),
  tasks: (project: string, sid: string, limit: number, offset = 0, signal?: AbortSignal) => call<Task[]>(`${sessionPath(sid)}/tasks${query({ limit, offset })}`, project, { signal }),
  control: (project: string, sid: string, action: 'stop' | 'close' | 'resume') => call<Session>(`${sessionPath(sid)}/${action}`, project, post()),
  approve: (project: string, sid: string, requestId: string, optionId: string) => call<void>(`${sessionPath(sid)}/approvals/${enc(requestId)}`, project, post({ optionId })),
  action: <T>(project: string, sid: string, action: Action, data: object = {}) => call<{ result: T }>(`${sessionPath(sid)}/actions/${action}`, project, post({ data })),
  latestHistory: (project: string, sid: string, limit: number, signal?: AbortSignal) => call<LatestHistoryPage>(`${sessionPath(sid)}/history${query({ latest: true, limit })}`, project, { signal }),
  history: (project: string, sid: string, params: { after?: number; before?: number; limit: number }, signal?: AbortSignal) => call<HistoryPage>(`${sessionPath(sid)}/history${query(params)}`, project, { signal }),
  stream: (project: string, sid: string, after: number) => `/api/v1${base}${sessionPath(sid)}/events${query({ project_id: project, after })}`,
  export: (project: string, sid: string) => call<string>(`${sessionPath(sid)}/export`, project, { text: true }),
  resources: (project: string, params: { collection?: Collection; q?: string; limit?: number }, signal?: AbortSignal) => call<{ resources: AgentResource[] }>(`/resources${query(params)}`, project, { signal }),
  resource: (project: string, collection: Collection, id: string) => call<AgentResource & { text: string }>(`/resources/${enc(collection)}/${enc(id)}`, project),
  instructions: (project: string, id: string, signal?: AbortSignal) => call<Instructions>(`/instructions/${enc(id)}`, project, { signal }),
  saveInstructions: (project: string, id: string, text: string, version: string | null) => call<Instructions>(`/instructions/${enc(id)}`, project, put({ text, version })),
}

export const providerNames: Record<string, string> = { omp: 'OMP', codex: 'Codex', agy: 'Antigravity' }
export function providerName(id: string) { return providerNames[id] ?? id }
export function isActive(status: Status) { return status === 'starting' || status === 'running' || status === 'waiting_approval' || status === 'cancelling' }
