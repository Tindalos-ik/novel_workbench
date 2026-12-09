import { expect, it } from 'vitest'
import { sample } from '../../test/resource'
import { reorder } from './order'
import { ordered } from '../../shared/resource'

const a = sample({ id: 'a', order: 1, meta: { key: 'stable' } })
const b = sample({ id: 'b', order: 2 })
const c = sample({ id: 'c', order: 3, parent_id: 'v2' })

it('跨卷移动仅改变被拖章节的父卷和排序，保持稳定 ID', () => {
  const patches = reorder([a, b, c], a, { parent: 'v2', anchor: c.id, edge: 'after' })
  expect(patches).toEqual([{ resource: a, order: 1027, moved: true }])
})

it('卷内前后移动和移动到空卷的首个位置', () => {
  expect(reorder([a, b], b, { parent: 'v1', anchor: a.id })).toEqual([{ resource: b, order: -1023, moved: true }])
  expect(reorder([a, b], a, { parent: 'v1', anchor: b.id, edge: 'after' })[0].order).toBeGreaterThan(b.order)
  expect(reorder([a, b], a, { parent: 'empty' })).toEqual([{ resource: a, order: 0, moved: true }])
  expect(reorder([a, b], b, { parent: 'v1', anchor: a.id, edge: 'after' })).toEqual([])
})

it('目标相邻排序值相同或无法插入浮点数时重新分配间距', () => {
  const peers = [1, 1 + Number.EPSILON].map((order) => [a, { ...b, order }])
  for (const [first, second] of peers) {
    const patches = reorder([first, second, c], c, { parent: 'v1', anchor: second.id })
    const destination = patches.map(({ resource, order }) => ({ ...resource, order })).sort(ordered)
    expect(destination.map(({ id, order }) => [id, order])).toEqual([['a', 0], ['c', 1024], ['b', 2048]])
  }
})
