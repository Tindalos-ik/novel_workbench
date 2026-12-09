import { expect, it } from 'vitest'
import { sample } from '../../test/resource'
import { outlineFor } from './links'

it('按层级和稳定目标 ID 跳转，不依赖标题或章节顺序', () => {
  const entries = [
    sample({ id: 'book', kind: 'outline', meta: { scope: 'book', target_id: null } }),
    sample({ id: 'volume', kind: 'outline', meta: { scope: 'volume', target_id: 'target' } }),
    sample({ id: 'chapter', kind: 'outline', meta: { scope: 'chapter', target_id: 'target' }, title: '已重命名', order: 11 }),
  ]
  expect(outlineFor(entries, 'book', null)?.id).toBe('book')
  expect(outlineFor(entries, 'volume', 'target')?.id).toBe('volume')
  expect(outlineFor(entries, 'chapter', 'target')?.id).toBe('chapter')
  expect(outlineFor(entries, 'chapter', 'absent')).toBeUndefined()
})
