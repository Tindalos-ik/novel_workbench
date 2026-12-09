import { ordered } from '../../shared/resource'
import type { Resource } from '../../shared/workbench'

export interface Placement { parent: string | null; anchor?: string; edge?: 'before' | 'after' }
export interface PositionPatch { resource: Resource; order: number; moved: boolean }

const orderStep = 1024

function between(before?: number, after?: number) {
  const order = before === undefined ? (after === undefined ? 0 : after - Math.max(orderStep, Math.abs(after) * Number.EPSILON * 2))
    : after === undefined ? before + Math.max(orderStep, Math.abs(before) * Number.EPSILON * 2) : before / 2 + after / 2
  return Number.isFinite(order) && (before === undefined || before < order) && (after === undefined || order < after) ? order : null
}

export function reorder(items: Resource[], item: Resource, placement: Placement): PositionPatch[] {
  if (item.id === placement.anchor) return []
  const siblings = items.filter((other) => other.parent_id === placement.parent).sort(ordered)
  const original = siblings.findIndex((other) => other.id === item.id)
  if (original !== -1) siblings.splice(original, 1)
  const anchor = siblings.findIndex((other) => other.id === placement.anchor)
  if (placement.anchor && anchor === -1) return []
  const index = anchor < 0 ? siblings.length : anchor + (placement.edge === 'after' ? 1 : 0)
  if (item.parent_id === placement.parent && original === index) return []
  const order = between(siblings[index - 1]?.order, siblings[index]?.order)
  if (order !== null) return [{ resource: item, order, moved: true }]

  // Equal or adjacent floating-point positions leave no room for insertion.
  siblings.splice(index, 0, item)
  return siblings.flatMap((resource, rank) => {
    const order = rank * orderStep
    const moved = resource.id === item.id
    return moved || resource.order !== order ? [{ resource, order, moved }] : []
  })
}
