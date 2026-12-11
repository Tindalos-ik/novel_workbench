import type { Resource } from '../shared/workbench'

export function sample(fields: Partial<Resource> = {}): Resource {
  return { id: 'r1', title: '资源', kind: 'chapter', order: 1024, parent_id: 'v1', body: '', meta: {}, tags: [],
    path: 'chapters/v1/r1.md', version: 'v1', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z', words: 0, ...fields }
}
