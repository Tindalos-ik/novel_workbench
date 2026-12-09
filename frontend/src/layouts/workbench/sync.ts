import { collections } from '../../shared/api'
import type { Collection } from '../../shared/workbench'

export const recentProjectsKey = ['projects', 'recent'] as const

export function readFileChange(data: string): { collections: Collection[]; project: boolean } | null {
  try {
    const change = JSON.parse(data)
    if (!Array.isArray(change?.collections) || typeof change.project !== 'boolean') return null
    const affected = collections.filter((collection) => change.collections.includes(collection))
    if (affected.length !== new Set(change.collections).size) return null
    return { collections: affected, project: change.project }
  } catch { return null }
}
