import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import type { Role, RoleSnapshot } from './api'
import { RoleMarkdown } from './RoleMarkdown'
import { RoleResourceRuleEditor } from './RoleResources'
import { RoleSnapshotView } from './RoleSnapshotView'
import { emptyRole, filterRoles, moveSkill, setConfigValue, tagValues } from './model'

const role: Role = { ...emptyRole, id: 'editor', name: '审稿 Agent', description: '一致性检查', category: '编辑', tags: ['审阅'], createdAt: '', updatedAt: '', skills: ['structure', 'tone'] }

it('matches role text while retaining exact category and tag restrictions', () => {
  const another = { ...role, id: 'writer', category: '创作', tags: ['审阅手稿'] }
  expect(filterRoles([role, another], ' AGENT ', '编辑', '审阅')).toEqual([role])
  expect(filterRoles([role, another], '一致性', '', '审阅')).toEqual([role])
  expect(tagValues('审阅， 草稿,审阅\n修订')).toEqual(['审阅', '草稿', '修订'])
})

it('reorders Skills without mutating the saved order, and removes only the selected native field', () => {
  expect(moveSkill(role.skills, 0, 1)).toEqual(['tone', 'structure'])
  expect(moveSkill(role.skills, 1, 1)).toBe(role.skills)
  expect(role.skills).toEqual(['structure', 'tone'])
  const config = { permission: 'read', useTools: true, limit: 0 }
  expect(setConfigValue(config, 'permission')).toEqual({ useTools: true, limit: 0 })
  expect(setConfigValue(config, 'useTools', false)).toEqual({ ...config, useTools: false })
})

it.each([undefined, null])('lets a previous chapters rule use the default with count %s, without removing explicit numeric bounds', count => {
  const html = renderToStaticMarkup(createElement(RoleResourceRuleEditor, { value: [{ selector: 'previous_chapters', count }], onChange: () => {} }))
  const field = html.match(/<input[^>]*type="number"[^>]*>/)?.[0]
  expect(field).toBeDefined()
  expect(field).not.toContain('required')
  expect(field).toContain('placeholder="留空时默认 1 章"')
  expect(field).toContain('min="1"')
  expect(field).toContain('max="50"')
  expect(field).toContain('step="1"')
})

it('keeps execution blockers and test write risks outside closed configuration details', () => {
  const snapshot: RoleSnapshot = { role, provider: 'agy', effective: { model: 'native-model' }, sources: { model: 'override' }, overrides: {},
    skills: [{ id: 'structure', status: 'available', delivery: 'prompt' }, { id: 'tone', status: 'missing', delivery: 'none' }],
    resources: [], resourceDetails: [], timeout: null, format: null, warnings: ['原生模型目录未冻结', '额外提醒'],
    errors: ['请选择当前章节。'], instructionMode: 'userMessage', resourcesDeferred: true, roleTest: true, draft: true }
  const html = renderToStaticMarkup(createElement(RoleSnapshotView, { snapshot, preview: true }))
  const main = html.slice(0, html.indexOf('<details>'))
  expect(main).toContain('请选择当前章节。')
  expect(main).toContain('随首条用户消息传递（计划）')
  expect(main).toContain('未找到')
  expect(main).toContain('测试可能写入文件')
  expect(main).toContain('待运行时解析')
  expect(html).not.toContain('已加载')
  expect(main).toContain('本次覆盖')
  expect(main).toContain('未保存草稿')
  expect(html).toContain('<details><summary>配置提醒</summary><ul><li>原生模型目录未冻结</li><li>额外提醒</li></ul></details>')
})

it('does not fetch imported embedded images or turn executable links into anchors in Markdown previews', () => {
  const markup = renderToStaticMarkup(createElement(RoleMarkdown, { text: '![跟踪图](https://example.invalid/1)\n\n[执行](javascript:alert%281%29)\n\n[网页](https://example.invalid/2)\n\n<script>alert(1)</script>' }))
  expect(markup).toContain('跟踪图')
  expect(markup).not.toContain('example.invalid/1')
  expect(markup).not.toContain('javascript:')
  expect(markup).not.toContain('<script')
  expect(markup).toContain('rel="noopener noreferrer"')
})
