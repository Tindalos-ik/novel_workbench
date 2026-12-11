import { afterEach, expect, it, vi } from 'vitest'
import { workflows } from './api'

const recordedRequests = (reply: () => Response) => {
  const fetch = vi.fn(async (_url: string, _init: RequestInit) => reply())
  vi.stubGlobal('fetch', fetch)
  return fetch
}

afterEach(() => vi.unstubAllGlobals())

it('sends typed values exactly as chosen in the run form and scopes routes to the active project', async () => {
  const fetch = recordedRequests(() => Response.json({ id: 'execution' }, { status: 202 }))
  const inputs = { keep: false, quota: 0, chapter: { collection: 'chapters', id: 'chapter-a' }, notes: ['海'] }
  await workflows.start('n-square', 'chapter/idea #1', inputs)
  const [[url, init]] = fetch.mock.calls
  expect(url).toBe('/api/workflows/chapter%2Fidea%20%231/runs')
  expect(new Headers(init.headers).get('X-Project-Id')).toBe('n-square')
  expect(init.method).toBe('POST')
  expect(JSON.parse(String(init.body))).toEqual({ inputs })
})

it('surfaces an apply conflict with the server explanation rather than reporting success', async () => {
  recordedRequests(() => Response.json({ detail: '正式章节已被其他编辑器修改' }, { status: 409 }))
  await expect(workflows.applyArtifact('book-a', 'draft#1', { confirmed: true })).rejects.toMatchObject({
    status: 409, message: '正式章节已被其他编辑器修改',
  })
})
