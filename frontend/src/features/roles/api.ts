import { queryOptions } from '@tanstack/react-query'
import { request } from '../../shared/api'
import type { Collection } from '../../shared/workbench'
import type { ResourceRef, Values } from '../agent/api'

export type RoleFormat = 'markdown' | 'text' | 'json'
export type RuleSelector = 'total_outline' | 'volume_outline' | 'chapter_outline' | 'chapter' | 'previous_chapters' | 'worldbuilding' | 'task_references'
export interface ResourceRule {
  selector: RuleSelector
  required?: boolean
  delivery?: 'reference' | 'excerpt'
  count?: number | null
  kind?: string | null
  collection?: Collection | null
}
export interface RoleDraft {
  schemaVersion: 1
  name: string
  description: string
  icon: string
  color: string
  category: string
  tags: string[]
  enabled: boolean
  instructions: string
  provider: string | null
  config: Values
  skills: string[]
  resourceRules: ResourceRule[]
  timeout: number | null
  format: RoleFormat | null
}
export interface Role extends RoleDraft { id: string; createdAt: string; updatedAt: string }
export interface RoleOverrides {
  provider?: string
  config?: Values
  addSkills?: string[]
  removeSkills?: string[]
  timeout?: number | null
  format?: RoleFormat | null
  resourceRefs?: ResourceRef[]
  chapter?: ResourceRef
  volume?: ResourceRef
}
export interface RoleSkill {
  id: string
  status: 'available' | 'missing' | 'disabled' | 'incompatible' | 'unreadable' | 'unresolved'
  delivery: 'prompt' | 'none'
  version?: string
}
export interface RoleSnapshot {
  role: Role
  provider: string | null
  effective: Values
  sources: Record<string, string>
  overrides: RoleOverrides
  skills: RoleSkill[]
  resources: ResourceRef[]
  resourceDetails: (ResourceRef & { title?: string; delivery: 'reference' | 'excerpt' })[]
  timeout: number | null
  format: RoleFormat | null
  warnings: string[]
  errors: string[]
  instructionMode: 'userMessage' | 'none'
  resourcesDeferred: boolean
  roleTest?: boolean
  draft?: boolean
}
export interface RoleTemplate { id: string; name: string; description: string; draft: RoleDraft; suggestedSkills: string[] }
export interface SkillEntry { id: string; name: string; enabled: boolean; readable?: boolean }
export interface SkillDetail extends SkillEntry { content: string; version: string }
export interface RolePreviewInput { roleId?: string; roleDraft?: RoleDraft; roleOverrides?: RoleOverrides; roleTest?: boolean }
interface ImpactWorkflow { id: string; projectId: string; name: string; nodeIds: string[] }
interface ImpactSession { id: string; projectId: string; title: string; status: string; origin?: string }
interface ImpactExecution { id: string; projectId: string; workflowId: string; status: string }
export interface RoleImpact {
  workflows: ImpactWorkflow[]; sessions: ImpactSession[]; executions: ImpactExecution[]
  activeSessions: ImpactSession[]; activeExecutions: ImpactExecution[]
}
export interface RoleImportResult { role: Role; warnings: string[]; errors: string[]; conflict: boolean }

const base = '/agents/roles'
const enc = encodeURIComponent
function call<T>(path: string, options: Parameters<typeof request>[1] = {}) {
  return request<T>(base + path, { ...options, agent: true })
}
const post = (data: object) => ({ method: 'POST', data })
export const listRoles = (signal?: AbortSignal) => call<Role[]>('', { signal })
export const getRole = (id: string, signal?: AbortSignal) => call<Role>(`/${enc(id)}`, { signal })
export const previewRole = (input: RolePreviewInput, project?: string, signal?: AbortSignal) => call<RoleSnapshot>('/preview', { ...post(input), project, signal })
export const roleApi = {
  create: (draft: RoleDraft) => call<Role>('', post(draft)),
  update: (id: string, draft: Partial<RoleDraft>) => call<Role>(`/${enc(id)}`, { method: 'PATCH', data: draft }),
  copy: (id: string) => call<Role>(`/${enc(id)}/copy`, post({})),
  impact: (id: string, signal?: AbortSignal) => call<RoleImpact>(`/${enc(id)}/impact`, { signal }),
  remove: (id: string, confirm: boolean) => call<void>(`/${enc(id)}${confirm ? '?confirm=true' : ''}`, { method: 'DELETE' }),
  templates: (signal?: AbortSignal) => call<RoleTemplate[]>('/templates', { signal }),
  export: (id: string) => call<Role>(`/${enc(id)}/export`),
  import: (role: object, options: { preview: boolean; conflict?: 'new' | 'replace' }) => call<RoleImportResult>('/import', post({ role, ...options })),
  skills: (signal?: AbortSignal) => call<SkillEntry[]>('/skills', { signal }),
  skill: (id: string, signal?: AbortSignal) => call<SkillDetail>(`/skills/${enc(id)}`, { signal }),
  saveSkill: (id: string, content: string, version: string) => call<SkillDetail>(`/skills/${enc(id)}`, { method: 'PUT', data: { content, version } }),
}

export const rolesQueryOptions = () => queryOptions({ queryKey: ['roles', 'list'], queryFn: ({ signal }) => listRoles(signal), retry: false })
export const roleQueryOptions = (id: string) => queryOptions({ queryKey: ['roles', 'definition', id], queryFn: ({ signal }) => getRole(id, signal), retry: false })
export const roleSkillsQueryOptions = () => queryOptions({ queryKey: ['roles', 'skills'], queryFn: ({ signal }) => roleApi.skills(signal), retry: false })
export const roleSkillQueryOptions = (id: string) => queryOptions({ queryKey: ['roles', 'skills', id], queryFn: ({ signal }) => roleApi.skill(id, signal), retry: false })
export const rolePreviewKey = ['roles', 'preview'] as const
export const rolePreviewQueryOptions = (input: RolePreviewInput, project?: string) => queryOptions({
  queryKey: [...rolePreviewKey, project ?? null, input],
  queryFn: ({ signal }) => previewRole(input, project, signal), retry: false, gcTime: 0,
})
