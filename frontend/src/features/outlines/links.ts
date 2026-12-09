import type { Resource } from '../../shared/workbench'

export type Scope = 'book' | 'volume' | 'chapter'
export const scopeLabels: Record<Scope, string> = { book: '总纲', volume: '分卷大纲', chapter: '章节细纲' }
export const scopeOf = (item: Resource): Scope => item.meta.scope === 'chapter' || item.meta.scope === 'volume' ? item.meta.scope : 'book'
export const outlineFor = (items: Resource[], scope: Scope, id: string | null) => items.find((item) =>
  item.meta.scope === scope && (item.meta.target_id ?? null) === id,
)
