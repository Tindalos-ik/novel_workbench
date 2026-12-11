import { describe, expect, it } from 'vitest'
import type { Resource } from '../../shared/workbench'
import { editPatch, folderOptions, listRows, matches, nextOrder, readCorpusFile, type Filters } from './model'

function record(id: string, kind: Resource['kind'], fields: Partial<Resource> = {}): Resource {
  return {
    id, kind, title: id, parent_id: null, order: 0, body: '', meta: {}, tags: [], path: `worldbuilding/${id}.md`, version: '1',
    created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z', words: 0, ...fields,
  }
}

const filters: Filters = { query: '', tag: '', chapter: '', status: '', timeline: '' }

const world = [
  record('城镇设定', 'worldbuilding', { parent_id: '城镇', tags: ['地图'] }),
  record('城镇', 'category', { parent_id: '地理' }),
  record('地理', 'category'),
  record('门派', 'category', { order: 1 }),
  record('同名设定', 'worldbuilding', { parent_id: '门派', body: '城镇设定' }),
]

describe('资料树', () => {
  it('折叠分类后仍可通过标题搜索揭示命中文档的完整祖先路径', () => {
    const collapsed = new Set(['地理', '城镇'])
    expect(listRows(world, collapsed).map(row => row.record.id)).toEqual(['地理', '门派', '同名设定'])
    const search = { ...filters, query: '城镇设定' }
    expect(listRows(world, collapsed, item => matches('worldbuilding', item, search))
      .map(({ record: item, depth }) => [item.id, depth])).toEqual([['地理', 0], ['城镇', 1], ['城镇设定', 2]])
  })

  it('移动分类时不允许选择自身或任意后代，保留可用位置的完整路径', () => {
    expect(folderOptions(world, 'category', '地理')).toEqual([{ id: '门派', label: '门派' }])
    expect(folderOptions(world, 'category')).toContainEqual({ id: '城镇', label: '地理 / 城镇' })
  })
})

it('可在别名命中的人物中继续按标签精确筛选', () => {
  const person = record('明空', 'character', { tags: ['主角'], meta: { aliases: ['星辰'] } })
  expect(matches('characters', person, { ...filters, query: '星辰', tag: '主角' })).toBe(true)
  expect(matches('characters', person, { ...filters, query: '星辰', tag: '配角' })).toBe(false)
})

it('同一时间线只依赖独立排序值，支持小数并与其他时间线分离', () => {
  const story = [
    record('甲', 'timeline'), record('乙', 'timeline'),
    record('复国', 'event', { parent_id: '甲', order: 4, meta: { time: '开天之前' } }),
    record('旧国', 'event', { parent_id: '甲', order: 3.5, meta: { time: '百年以后' } }),
    record('异线', 'event', { parent_id: '乙', order: 100, meta: { time: '百年以后' } }),
  ]
  expect(listRows(story, new Set(), item => matches('timelines', item, { ...filters, timeline: '甲' }))
    .map(row => row.record.id)).toEqual(['甲', '旧国', '复国'])
  expect(listRows(story, new Set(), item => matches('timelines', item, { ...filters, timeline: '甲', query: '百年' }))
    .map(row => row.record.id)).toEqual(['甲', '旧国'])
  expect(nextOrder(story, '甲')).toBe(5)
})

it.each(['setup_chapter_id', 'planned_payoff_chapter_id', 'actual_payoff_chapter_id'])('联合筛选伏笔状态与 %s', key => {
  const item = record('伏笔', 'foreshadowing', { meta: { status: 'partial', [key]: '章一' } })
  expect(matches('foreshadowing', item, { ...filters, status: 'partial', chapter: '章一' })).toBe(true)
  expect(matches('foreshadowing', item, { ...filters, status: 'resolved', chapter: '章一' })).toBe(false)
  expect(matches('foreshadowing', item, { ...filters, status: 'partial', chapter: '章二' })).toBe(false)
})

it('未决定埋设章节的伏笔仍可按默认的计划埋设状态查找', () => {
  const item = record('伏笔', 'foreshadowing', { meta: { setup_location: '古塔' } })
  expect(matches('foreshadowing', item, { ...filters, status: 'planned' })).toBe(true)
  expect(matches('foreshadowing', item, { ...filters, status: 'planned', chapter: '古塔' })).toBe(false)
})

describe('属性保存', () => {
  const relation = { character_id: '目标人物', type: '故交', description: '' }
  const original = record('明空', 'character', { body: '初稿', meta: { relationships: [relation], identity: '学生' } })

  it('移除最后一条关系时发送空列表，并保留其他来源修改的字段和正文', () => {
    const draft = { ...original, meta: { ...original.meta, relationships: [] } }
    const latest = { ...original, version: '2', body: '新正文', meta: { ...original.meta, identity: '教师' } }
    expect(editPatch(original, draft, latest)).toEqual({ meta: { relationships: [], identity: '教师' } })
  })

  it('拒绝覆盖被外部改过的同一关系，但不重写已同步成同样值的关系', () => {
    const draft = { ...original, meta: { ...original.meta, relationships: [{ ...relation, type: '仇敌' }] } }
    const latest = { ...original, meta: { ...original.meta, relationships: [{ ...relation, type: '师徒' }] } }
    expect(() => editPatch(original, draft, latest)).toThrow('此表单中的字段已被其他操作更新')
    expect(editPatch(original, draft, { ...draft, version: '3' })).toEqual({})
  })
})

describe('语料导入与搜索', () => {
  it.each(['.md', '.MARKDOWN', '.TXT'])('导入 UTF-8 的 %s，保留正文与原始文件名', async extension => {
    const name = `  茶楼.记述  ${extension}`
    const body = '## 亭中谈话\r\n\r\n霜叶。\r\n'
    const data = await readCorpusFile(new File([`\uFEFF${body}`], name))
    expect(data).toEqual({ title: '茶楼.记述', body, meta: { source: name, notes: '' } })
    expect(matches('corpus', record('语料', 'corpus', { ...data }), { ...filters, query: '霜叶' })).toBe(true)
  })

  it('拒绝带双重扩展名的非文本文件、无标题文件及无法解码的内容', async () => {
    await expect(readCorpusFile(new File(['一段'], '示例.md.exe'))).rejects.toThrow('请选择 Markdown 或 TXT 文件')
    await expect(readCorpusFile(new File(['一段'], '.TXT'))).rejects.toThrow('文件名不能为空')
    await expect(readCorpusFile(new File([new Uint8Array([0xff])], '坏编码.md'))).rejects.toThrow('不是有效的 UTF-8')
  })
})
