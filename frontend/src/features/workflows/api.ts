import { request } from '../../shared/api'
import type { ResourceRef } from '../agent/api'
import type { RoleSnapshot } from '../roles/api'

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json }
export type JsonMap = Record<string, Json>
export type NodeType = 'start' | 'resource' | 'prompt' | 'agent' | 'condition' | 'review' | 'output' | 'end'
export type InputType = 'text' | 'long_text' | 'number' | 'boolean' | 'select' | 'multiselect' | 'chapter' | 'volume' | 'outline' | 'worldbuilding' | 'character' | 'timeline' | 'foreshadowing' | 'corpus' | 'resource'
export interface WorkflowInput { id: string; label: string; type: InputType; required: boolean; default?: Json; options?: string[]; multiple?: boolean }
export type StartResource = JsonMap & { id: string; name: string }
export type PortType = 'any' | 'string' | 'number' | 'boolean' | 'object' | 'array' | 'resource' | 'artifact'
export interface Port { id: string; type: PortType; required?: boolean }
export interface Point { x: number; y: number }
export interface WorkflowNode {
  id: string; type: NodeType; name: string; description: string; config: JsonMap; inputs: Port[]; outputs: Port[]; position: Point
  strategy: { timeout_seconds?: number; max_retries?: number; on_failure?: 'fail' | 'skip' }
}
export interface WorkflowEdge { id: string; source: string; source_port?: string; target: string; target_port?: string; branch?: 'true' | 'false' | null }
export interface Definition {
  id: string; name: string; description: string; project_id: string; category: string; inputs: WorkflowInput[]
  nodes: WorkflowNode[]; edges: WorkflowEdge[]; outputs: Record<string, string>; layout: JsonMap; version: number; created_at: string; updated_at: string
}
export interface Descriptor {
  type: NodeType; name: string; category: string; description: string; icon: string; inputs: Port[]; outputs: Port[]
  fields: { id: string; label: string; type: string; required?: boolean; options?: string[]; default?: Json }[]
}
export interface Issue { code?: string; message: string; node_id?: string | null; edge_id?: string; field?: string; severity?: string }
export interface Validation { valid: boolean; errors: Issue[]; warnings?: Issue[] }
export interface Attempt {
  id?: string; status?: string; inputs?: unknown; output?: unknown; error?: unknown; metadata?: Record<string, unknown>
  roleSnapshot?: RoleSnapshot
  session_id?: string; task_id?: string; started_at?: string; finished_at?: string | null; feedback?: string; reviewer_feedback?: string
}
export interface Review { content?: Json; reference?: Json; resources?: Json; revision_node?: string | null; max_revisions?: number; revision_count?: number; attempt_id?: string; actions?: string[] }
export interface NodeRun extends Attempt { status: string; attempts: Attempt[]; review?: Review | null }
export interface Run {
  id: string; workflow_id: string; snapshot: Definition; inputs: JsonMap; status: string; nodes: Record<string, NodeRun>
  roleSnapshots?: Record<string, RoleSnapshot>
  artifacts: (string | Artifact)[]; created_at: string; updated_at: string; finished_at?: string | null; pause_requested?: boolean
  result?: { output: unknown; resources?: ResourceRef[]; statistics?: Record<string, number> } | null; error?: unknown
}
export interface WorkflowEvent { seq: number; execution_id: string; kind: string; time: string; data: Record<string, unknown> }
export interface Artifact {
  id: string; execution_id: string; node_id: string; project_id: string; name: string; type: string; format: string; content: Json; status: string
  resources: ResourceRef[]; created_at?: string; updated_at?: string; effect?: { mode?: string; target?: Json; resource?: Json }; path?: string
  application?: { mode?: string; path?: string; resource?: ResourceRef }
}
export type Control = { action: 'pause' | 'resume' | 'cancel' | 'retry' | 'review'; payload: JsonMap }
export const workflowKey = (project: string) => ['workflows', project] as const
const id = encodeURIComponent
const execution = (run: string) => `/runs/${id(run)}`
const artifact = (entry: string) => `/artifacts/${id(entry)}`
function withQuery(path: string, values: Record<string, string | number | undefined>) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) if (value !== undefined) params.set(key, String(value))
  return `${path}?${params}`
}
function call<T>(project: string, path: string, options: { signal?: AbortSignal; method?: string; data?: object } = {}) {
  return request<T>(path, { project, base: '/api/workflows', ...options })
}
export const workflows = {
  definitions: (project: string, signal?: AbortSignal) => call<Definition[]>(project, '', { signal }),
  templates: (project: string, signal?: AbortSignal) => call<Definition[]>(project, '/templates', { signal }),
  registry: (project: string, signal?: AbortSignal) => call<Descriptor[]>(project, '/registry', { signal }),
  skills: (project: string, signal?: AbortSignal) => call<{ id: string; name: string }[]>(project, withQuery('/skills', { project_id: project }), { signal }),
  validate: (project: string, definition: Definition) => call<Validation>(project, '/validate', { method: 'POST', data: definition }),
  create: (project: string, definition: Definition) => call<Definition>(project, '', { method: 'POST', data: definition }),
  update: (project: string, definition: Definition) => call<Definition>(project, `/${id(definition.id)}`, { method: 'PUT', data: definition }),
  remove: (project: string, definition: string) => call<void>(project, `/${id(definition)}`, { method: 'DELETE' }),
  start: (project: string, definition: string, inputs: JsonMap) => call<Run>(project, `/${id(definition)}/runs`, { method: 'POST', data: { inputs } }),
  runs: (project: string, params: { limit: number; offset?: number; status?: string }, signal?: AbortSignal) => call<Run[]>(project, withQuery('/runs', params), { signal }),
  run: (project: string, run: string, signal?: AbortSignal) => call<Run>(project, execution(run), { signal }),
  events: (project: string, run: string, after: number, limit: number, signal?: AbortSignal) => call<WorkflowEvent[]>(project, withQuery(`${execution(run)}/events`, { after, limit }), { signal }),
  control: (project: string, run: string, data: Control) => call<Run>(project, `${execution(run)}/control`, { method: 'POST', data }),
  artifacts: (project: string, params: { execution_id?: string; limit: number; offset?: number }, signal?: AbortSignal) => call<Artifact[]>(project, withQuery('/artifacts', params), { signal }),
  artifact: (project: string, entry: string, signal?: AbortSignal) => call<Artifact>(project, artifact(entry), { signal }),
  editArtifact: (project: string, entry: string, data: { name?: string; content?: Json; status?: string; updated_at?: string }) => call<Artifact>(project, artifact(entry), { method: 'PATCH', data }),
  applyArtifact: (project: string, entry: string, data: JsonMap) => call<Artifact>(project, `${artifact(entry)}/apply`, { method: 'POST', data }),
}
