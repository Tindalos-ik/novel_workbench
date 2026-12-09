import type { Collection, Resource } from './workbench'

export interface DocumentRef { collection: Collection; id: string }
export const documentKey = ({ collection, id }: DocumentRef) => collection + ':' + id
export const editorId = (ref: DocumentRef) => 'prose-' + documentKey(ref)

export const kindLabel: Record<Resource['kind'], string> = {
  volume: '分卷', chapter: '章节', outline: '大纲', category: '分类', worldbuilding: '世界观设定',
  character: '人物卡片', timeline: '时间线', event: '事件', foreshadowing: '伏笔', corpus: '语料',
}

export const ordered = (a: Resource, b: Resource) => a.order - b.order || (a.id < b.id ? -1 : a.id === b.id ? 0 : 1)
export const matches = (title: string, term: string) => title.toLocaleLowerCase().includes(term.trim().toLocaleLowerCase())
