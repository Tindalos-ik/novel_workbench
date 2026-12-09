import type { Collection, Resource } from '../../shared/workbench'

export const modules = {
  worldbuilding: { title: '世界观', item: '设定', kind: 'worldbuilding' },
  characters: { title: '人物', item: '人物', kind: 'character' },
  timelines: { title: '时间线', item: '事件', kind: 'event' },
  foreshadowing: { title: '伏笔', item: '伏笔', kind: 'foreshadowing' },
  corpus: { title: '语料库', item: '语料', kind: 'corpus' },
} as const

export type LibraryCollection = keyof typeof modules
export const isLibrary = (collection: Collection): collection is LibraryCollection => Object.hasOwn(modules, collection)
export const isFolder = (record: Resource) => record.kind === 'category' || record.kind === 'timeline'
export const hasCategories = (collection: LibraryCollection) => collection === 'worldbuilding' || collection === 'corpus'

export const statuses = {
  planned: '计划埋设',
  planted: '已埋设',
  partial: '部分回收',
  resolved: '已回收',
  discarded: '已废弃',
} as const
export type Status = keyof typeof statuses
export const chapterFields = {
  setup_chapter_id: '埋设章节',
  planned_payoff_chapter_id: '预计回收章节',
  actual_payoff_chapter_id: '实际回收章节',
} as const
export type Relationship = { character_id: string; type: string; description: string }

export const characterBody = `## 人物性格

## 人物能力

## 人物动机

## 人物状态

- 当前身份：
- 当前境界或能力状态：
- 当前所在位置：
- 当前处境：
- 其他状态描述：
`

export function field<T>(resource: Resource, key: string, fallback: T): T {
  return (resource.meta[key] as T | undefined) ?? fallback
}

export const statusOf = (resource: Resource) => field<Status>(resource, 'status', 'planned')
export const reference = (resource: Resource, key: string) => field<string | null>(resource, key, null)
export const ids = (resource: Resource, key: string) => field<string[]>(resource, key, [])
export const relationships = (resource: Resource) => field<Relationship[]>(resource, 'relationships', [])
export const text = (resource: Resource, key: string) => field(resource, key, '')

export function wordsFromInput(input: string) {
  return [...new Set(input.split(/[,，、\n]/u).map(word => word.trim()).filter(Boolean))]
}

const byTitle = new Intl.Collator('zh-CN', { numeric: true })
export const orderResources = (a: Resource, b: Resource) => a.order - b.order || byTitle.compare(a.title, b.title) || a.id.localeCompare(b.id)

function tree(records: Resource[]) {
  const children = new Map<string | null, Resource[]>()
  for (const record of records) {
    const group = children.get(record.parent_id)
    if (group) group.push(record)
    else children.set(record.parent_id, [record])
  }
  for (const group of children.values()) group.sort(orderResources)
  return children
}

export type ResourceRow = { record: Resource; depth: number; hasChildren: boolean }

export function listRows(records: Resource[], collapsed: ReadonlySet<string>, match?: (record: Resource) => boolean): ResourceRow[] {
  const children = tree(records)
  const visible = new Set<string>()
  if (match) {
    const parents = new Map(records.map(({ id, parent_id }) => [id, parent_id]))
    for (const record of records) {
      if (!match(record)) continue
      let id: string | null = record.id
      while (id !== null && !visible.has(id)) {
        visible.add(id)
        id = parents.get(id) ?? null
      }
    }
  }
  const rows: ResourceRow[] = []
  function visit(parent: string | null, depth: number) {
    for (const record of children.get(parent) ?? []) {
      if (match && !visible.has(record.id)) continue
      const hasChildren = children.has(record.id)
      rows.push({ record, depth, hasChildren })
      if (hasChildren && (match || !collapsed.has(record.id))) visit(record.id, depth + 1)
    }
  }
  visit(null, 0)
  return rows
}

export function folderOptions(records: Resource[], kind: 'category' | 'timeline', exclude?: string) {
  const children = tree(records.filter(record => record.kind === kind))
  const result: { id: string; label: string }[] = []
  function visit(parent: string | null, prefix: string) {
    for (const record of children.get(parent) ?? []) {
      if (record.id === exclude) continue
      const label = prefix + record.title
      result.push({ id: record.id, label })
      visit(record.id, `${label} / `)
    }
  }
  visit(null, '')
  return result
}

export function nextOrder(records: Resource[], parent: string | null) {
  let max = -1
  for (const record of records) if (record.parent_id === parent) max = Math.max(max, record.order)
  return max + 1
}

export type Filters = { query: string; tag: string; timeline: string; status: string; chapter: string }

export function matches(collection: LibraryCollection, record: Resource, filters: Filters) {
  const query = filters.query.trim().toLowerCase()
  const titleMatches = !query || record.title.toLowerCase().includes(query)
  if (collection === 'timelines') {
    if (record.kind === 'timeline') return !query && (!filters.timeline || record.id === filters.timeline)
    return (!filters.timeline || record.parent_id === filters.timeline) && (titleMatches ||
      text(record, 'time').toLowerCase().includes(query) || text(record, 'location').toLowerCase().includes(query) ||
      record.tags.some(tag => tag.toLowerCase().includes(query)))
  }
  if (filters.tag && !record.tags.includes(filters.tag)) return false
  if (collection === 'characters') {
    return titleMatches || ids(record, 'aliases').some(alias => alias.toLowerCase().includes(query)) ||
      text(record, 'identity').toLowerCase().includes(query) || text(record, 'faction').toLowerCase().includes(query)
  }
  if (collection === 'foreshadowing') {
    return titleMatches && (!filters.status || statusOf(record) === filters.status) &&
      (!filters.chapter || Object.keys(chapterFields).some(key => reference(record, key) === filters.chapter))
  }
  if (collection === 'corpus' && record.kind === 'corpus') {
    return titleMatches || text(record, 'source').toLowerCase().includes(query) ||
      record.tags.some(tag => tag.toLowerCase().includes(query)) || record.body.toLowerCase().includes(query)
  }
  return titleMatches
}

export async function readCorpusFile(file: File): Promise<Pick<Resource, 'title' | 'body' | 'meta'>> {
  const extension = /\.(?:md|markdown|txt)$/iu
  if (!extension.test(file.name)) throw new Error('请选择 Markdown 或 TXT 文件。')
  const title = file.name.replace(extension, '').trim()
  if (!title) throw new Error('文件名不能为空。')
  const bytes = await file.arrayBuffer().catch(() => { throw new Error('无法读取文件，请重新选择。') })
  let body: string
  try {
    body = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    throw new Error('文件不是有效的 UTF-8 文本。')
  }
  return { title, body, meta: { source: file.name, notes: '' } }
}

function equal(a: unknown, b: unknown) {
  return a === b || (typeof a === 'object' && typeof b === 'object' && JSON.stringify(a) === JSON.stringify(b))
}

// Merge only fields the form edited: a background Markdown save must not overwrite metadata, or vice versa.
export function editPatch(original: Resource, draft: Resource, latest: Resource): Partial<Resource> {
  const patch: Partial<Resource> = {}
  function changed(before: unknown, wanted: unknown, current: unknown) {
    if (equal(before, wanted) || equal(current, wanted)) return false
    if (!equal(before, current)) throw new Error('此表单中的字段已被其他操作更新。请复制未保存的内容，关闭表单后重新编辑。')
    return true
  }
  for (const key of ['title', 'parent_id', 'order', 'tags'] as const) {
    if (changed(original[key], draft[key], latest[key])) Object.assign(patch, { [key]: draft[key] })
  }
  for (const [key, value] of Object.entries(draft.meta)) {
    if (changed(original.meta[key], value, latest.meta[key])) (patch.meta ??= { ...latest.meta })[key] = value
  }
  return patch
}
