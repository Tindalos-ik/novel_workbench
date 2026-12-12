import type { Collection } from '../../shared/workbench'
import type { ResourceRef, Value, Values } from '../agent/api'
import type { Role, RoleDraft, RoleFormat } from './api'

export const formats: Record<RoleFormat, string> = { markdown: 'Markdown', text: '纯文本', json: 'JSON' }
export const collectionNames: Record<Collection, string> = {
  volumes: '分卷', chapters: '章节', outlines: '大纲', worldbuilding: '世界观', characters: '人物', timelines: '时间线', foreshadowing: '伏笔', corpus: '语料',
}
export const resourceCollections = Object.entries(collectionNames) as [Collection, string][]
export const refKey = (ref: ResourceRef) => `${ref.collection}:${ref.id}`

export const emptyRole: RoleDraft = {
  schemaVersion: 1, name: '', description: '', icon: '', color: '', category: '', tags: [], enabled: true, instructions: '',
  provider: null, config: {}, skills: [], resourceRules: [], timeout: null, format: null,
}
export function editableRole({ id: _id, createdAt: _created, updatedAt: _updated, ...draft }: Role): RoleDraft { return draft }

export function filterRoles(roles: Role[], query: string, category = '', tag = '') {
  const needle = query.trim().toLowerCase()
  return roles.filter(role => (!category || role.category === category) && (!tag || role.tags.includes(tag)) &&
    (!needle || [role.name, role.description, role.category, ...role.tags].some(value => value.toLowerCase().includes(needle))))
}
export function setConfigValue(config: Values, id: string, value?: Value): Values {
  if (value === undefined) {
    if (!Object.hasOwn(config, id)) return config
    const { [id]: _removed, ...next } = config
    return next
  }
  return { ...config, [id]: value }
}
export function moveSkill(skills: string[], index: number, offset: -1 | 1): string[] {
  const destination = index + offset
  if (index < 0 || index >= skills.length || destination < 0 || destination >= skills.length) return skills
  const result = skills.slice()
  ;[result[index], result[destination]] = [result[destination], result[index]]
  return result
}
export function tagValues(text: string) {
  return [...new Set(text.split(/[,，\n]/).map(tag => tag.trim()).filter(Boolean))]
}
