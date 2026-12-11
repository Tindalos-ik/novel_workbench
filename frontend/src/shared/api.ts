import type { Collection, Project, Resource } from './workbench'

const prefix = '/api/v1'
const segment = encodeURIComponent

export const collections = ['volumes', 'chapters', 'outlines', 'worldbuilding', 'characters', 'timelines', 'foreshadowing', 'corpus'] as const satisfies readonly Collection[]

export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}

export const explain = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试。'

export async function request<T>(path: string, { project, data, method = 'GET', signal, agent, text, base = prefix }: {
  project?: string; data?: object; method?: string; signal?: AbortSignal; agent?: boolean; text?: boolean; base?: string
} = {}): Promise<T> {
  const headers = new Headers({ Accept: text ? 'text/markdown' : 'application/json' })
  if (project) headers.set('X-Project-Id', project)
  if (agent) headers.set('X-Workbench-Agent', '1')
  if (data) headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch(base + path, { method, signal, headers, body: data ? JSON.stringify(data) : undefined })
  } catch (error) {
    if (signal?.aborted) throw error
    throw new ApiError(0, '无法连接本地服务，请确认后端正在运行。')
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new ApiError(response.status, typeof payload?.detail === 'string' ? payload.detail : '本地服务请求失败（' + response.status + '）。')
  }
  if (response.status === 204) return undefined as T
  if (text) return await response.text() as T
  try { return await response.json() as T }
  catch { throw new ApiError(response.status, '本地服务未返回有效数据。') }
}

export type ProjectFields = Pick<Project, 'title' | 'author' | 'description'>

export const projects = {
  recent: (signal?: AbortSignal) => request<Project[]>('/projects/recent', { signal }),
  create: (data: ProjectFields & { path: string }) => request<Project>('/projects', { method: 'POST', data }),
  open: (path: string) => request<Project>('/projects/open', { method: 'POST', data: { path } }),
  update: (project: Project, data: ProjectFields) => request<Project>('/projects/' + segment(project.id), { method: 'PATCH', data: { ...data, version: project.version } }),
}

function resourceData({ title, kind, parent_id, order, body, meta, tags }: Partial<Resource>) {
  return { title, kind, parent_id, order, body, meta, tags }
}

export const resourceApi = {
  list: (project: string, collection: Collection, signal?: AbortSignal) => request<Resource[]>('/' + collection, { project, signal }),
  get: (project: string, collection: Collection, id: string) => request<Resource>('/' + collection + '/' + segment(id), { project }),
  create: (project: string, collection: Collection, data: Partial<Resource>) => request<Resource>('/' + collection, { project, method: 'POST', data: resourceData(data) }),
  update: (project: string, collection: Collection, id: string, data: Partial<Resource>) => {
    const { kind: _kind, ...fields } = resourceData(data)
    return request<Resource>('/' + collection + '/' + segment(id), { project, method: 'PATCH', data: { ...fields, version: data.version } })
  },
  remove: (project: string, collection: Collection, item: Resource) => request<void>('/' + collection + '/' + segment(item.id) + '?version=' + segment(item.version), { project, method: 'DELETE' }),
  events: (project: string) => prefix + '/events?project_id=' + segment(project),
}
