import { afterEach, expect, it, vi } from 'vitest'
import { listRoles, previewRole, roleApi } from './api'
import { emptyRole } from './model'

function fetchReplies(...replies: Response[]) {
  const fetch = vi.fn(async (_url: string, _init: RequestInit) => {
    const response = replies.shift()
    if (!response) throw new Error('意外的请求')
    return response
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const sample = { ...emptyRole, name: '审稿', id: 'ab'.repeat(16), createdAt: '2026-06-01', updatedAt: '2026-06-01' }

afterEach(() => vi.unstubAllGlobals())

it('keeps definitions global and sends explicit task refs, false, and nulls only to the project preview', async () => {
  const fetch = fetchReplies(Response.json([sample]), Response.json({ errors: ['章节不属于当前项目'] }))
  await listRoles()
  const chapter = { collection: 'chapters' as const, id: 'cb'.repeat(16) }
  await expect(previewRole({ roleId: sample.id, roleOverrides: { config: { useTools: false }, timeout: null, format: null, chapter }, roleTest: true }, 'book-a')).resolves.toMatchObject({ errors: ['章节不属于当前项目'] })
  const [[listUrl, listInit], [previewUrl, previewInit]] = fetch.mock.calls
  expect(listUrl).toBe('/api/v1/agents/roles')
  expect(new Headers(listInit.headers).get('X-Project-Id')).toBeNull()
  expect(previewUrl).toBe('/api/v1/agents/roles/preview')
  expect(new Headers(previewInit.headers).get('X-Project-Id')).toBe('book-a')
  expect(JSON.parse(String(previewInit.body))).toEqual({ roleId: sample.id, roleOverrides: { config: { useTools: false }, timeout: null, format: null, chapter }, roleTest: true })
})

it('lets import inspect an ID collision without replacement and preserves a late conflict', async () => {
  const fetch = fetchReplies(Response.json({ role: sample, conflict: true, warnings: ['导入默认停用'], errors: [] }), Response.json({ detail: '角色 ID 已存在' }, { status: 409 }))
  await expect(roleApi.import(sample, { preview: true })).resolves.toMatchObject({ conflict: true })
  await expect(roleApi.import(sample, { preview: false })).rejects.toMatchObject({ status: 409, message: '角色 ID 已存在' })
  expect(fetch.mock.calls.map(([url, init]) => [url, JSON.parse(String(init.body))])).toEqual([
    ['/api/v1/agents/roles/import', { role: sample, preview: true }],
    ['/api/v1/agents/roles/import', { role: sample, preview: false }],
  ])
})

it('does not send deletion consent without explicit confirmation, and uses the existing Skill version for CAS', async () => {
  const fetch = fetchReplies(Response.json({ detail: '工作流正在引用该角色' }, { status: 409 }), new Response(null, { status: 204 }),
    Response.json({ detail: '磁盘文件已变化' }, { status: 409 }))
  await expect(roleApi.remove(sample.id, false)).rejects.toMatchObject({ status: 409, message: '工作流正在引用该角色' })
  await roleApi.remove(sample.id, true)
  await expect(roleApi.saveSkill('纲要', '# 未保存', 'observed-version')).rejects.toMatchObject({ status: 409, message: '磁盘文件已变化' })
  expect(fetch.mock.calls.map(([url, init]) => [url, init.method, new Headers(init.headers).get('X-Workbench-Agent')])).toEqual([
    [`/api/v1/agents/roles/${sample.id}`, 'DELETE', '1'], [`/api/v1/agents/roles/${sample.id}?confirm=true`, 'DELETE', '1'],
    ['/api/v1/agents/roles/skills/%E7%BA%B2%E8%A6%81', 'PUT', '1'],
  ])
  expect(JSON.parse(String(fetch.mock.calls[2][1].body))).toEqual({ content: '# 未保存', version: 'observed-version' })
})
