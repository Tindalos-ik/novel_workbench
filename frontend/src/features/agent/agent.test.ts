import { describe, expect, it } from 'vitest'
import type { AgentEvent, Approval } from './api'
import { mergeEvents, updateApprovals } from './history'
import { timeline } from './timeline'
import { workspaceReference } from './Markdown'
import { selectedFiles } from './Composer'
import { createTabs, tabKey } from '../../layouts/workbench/tabs'

const event = (seq: number, kind: string, data: AgentEvent['data'], taskId = 'task') => ({ seq, kind, data, taskId, sessionId: 'session', time: '2026-01-01T00:00:00Z' })

it('merges replay and older pages by sequence across gaps without doubling streamed text', () => {
  const a = event(12, 'text.delta', { messageId: 'm', text: '潮' })
  const b = event(45, 'text.delta', { messageId: 'm', text: '声' })
  const end = event(48, 'message.end', { messageId: 'm', text: '潮声' })
  const result = timeline(mergeEvents([a, b], [b, end]))
  expect(result.rows).toMatchObject([{ type: 'assistant', text: '潮声', final: true, seq: 12 }])
  expect(mergeEvents([b, end], [a, b])).toEqual([a, b, end])
})

it('preserves message boundaries, keyed late snapshots and public tools in order', () => {
  const { rows } = timeline([
    event(1, 'message.start', { messageId: 'first' }), event(2, 'text.delta', { text: '开头' }),
    event(3, 'tool.start', { toolCallId: 'tool', name: 'read', arguments: { path: 'fixture' } }),
    event(4, 'message.start', { messageId: 'second' }), event(5, 'text.delta', { messageId: 'second', text: '后续' }),
    event(6, 'message.end', { messageId: 'first', text: '补正' }), event(7, 'text.delta', { text: '内容' }),
    event(8, 'tool.end', { toolCallId: 'tool', result: '可见内容' }), event(9, 'reasoning.summary', { text: '公开摘要' }),
    event(10, 'message.start', {}, 'later'), event(11, 'text.delta', { text: 'A' }, 'later'),
    event(12, 'message.start', {}, 'later'), event(13, 'text.delta', { messageId: 'late', text: 'B' }, 'later'),
  ])
  expect(rows).toMatchObject([
    { type: 'assistant', text: '补正' }, { type: 'tool', args: { path: 'fixture' }, result: '可见内容' },
    { type: 'assistant', text: '后续内容' }, { type: 'summary', text: '公开摘要' },
    { type: 'assistant', text: 'A' }, { type: 'assistant', text: 'B' },
  ])
})

it('removes pending snapshot approvals on replayed resolution without altering historical audit', () => {
  const pending: Approval = { taskId: 'task', requestId: 'first', description: '旧页之外', options: [{ id: 'deny', label: '拒绝' }] }
  const initial = new Map([[pending.requestId, pending]])
  const old = event(3, 'approval.request', pending as unknown as AgentEvent['data'])
  const resolved = event(900, 'approval.resolved', { requestId: 'first', outcome: 'expired' })
  expect(updateApprovals(initial, [resolved]).has('first')).toBe(false)
  expect(timeline(mergeEvents([resolved], [old])).rows).toMatchObject([{ type: 'approval', outcome: 'expired' }])
})

it('keeps document selection intact when closing a shared Agent tab', () => {
  const store = createTabs()
  const chapter = { collection: 'chapters', id: 'same-id', title: '章节草稿' } as const
  const active = { sessionId: 'same-id', title: '会话一' }
  const other = { sessionId: 'another', title: '会话二' }
  store.getState().open(chapter)
  store.getState().open(active)
  store.getState().open(other)
  store.getState().close(other)
  expect(store.getState().active).toMatchObject({ chapters: chapter, agent: active })
  store.getState().close(active)
  expect(store.getState().tabs.map(tabKey)).toEqual(['chapters:same-id'])
  expect(store.getState().active.chapters).toEqual(chapter)
})

it('replaces the saved role draft without activating it over the Skill tab', () => {
  const store = createTabs()
  const { open, replaceRole, close } = store.getState()
  const draft = { roleTab: 'roleDraft', id: 'draft', title: '新建角色' } as const
  const skill = { skillId: 'same-id', title: '编辑 Skill' }
  const role = { roleTab: 'role', id: 'same-id', title: '角色定义' } as const
  open(draft)
  open(skill)
  replaceRole(draft, role)
  expect(store.getState().active.agent).toBe(skill)
  expect(store.getState().tabs).toEqual([role, skill])
  close(skill)
  expect(store.getState().active.agent).toBe(role)
})

it('shows only Skill delivery evidenced by the runtime, not planned or user-supplied values', () => {
  const { rows } = timeline([
    event(1, 'notice', { transmittedSkills: ['only-a-plan'] }),
    event(2, 'role.context', { instructionMode: 'initial-user-message', transmittedSkills: ['dialogue', 'outline'] }),
    event(3, 'role.context', { instructionMode: 'none', transmittedSkills: [] }, 'next'),
  ])
  expect(rows.filter(row => row.type === 'role-context')).toMatchObject([
    { taskId: 'task', instructions: 'initial-user-message', skills: ['dialogue', 'outline'] },
    { taskId: 'next', instructions: 'none', skills: [] },
  ])
})

describe('Agent attachment and managed path boundary', () => {
  const volume = '1'.repeat(32), chapter = '2'.repeat(32), path = `chapters/${volume}/${chapter}.md`
  it('accepts bounded Windows/relative references but not encoded traversal, sibling roots or URI schemes', () => {
    expect(workspaceReference(`file:///C:/Novels/Story/${path}#L12`, 'c:\\novels\\story')).toEqual({ collection: 'chapters', id: chapter, path })
    expect(workspaceReference(`./${path}`, '/novel')).toEqual({ collection: 'chapters', id: chapter, path })
    for (const href of [`../${path}`, `%2e%2e/${path}`, `/novel-other/${path}`, `https://host/${path}`, `file://host/${path}`, `${path}?bad`, '%xx']) {
      expect(workspaceReference(href, '/novel'), href).toBeUndefined()
    }
  })
  it('rejects unsupported files and over-limit batches before encoding', () => {
    const image = new File(['png'], 'blue.png', { type: 'image/png' })
    expect(() => selectedFiles([], [image], false)).toThrow('不支持附件类型')
    expect(selectedFiles([], [image], true)[0].mimeType).toBe('image/png')
    const full = new File([new Uint8Array(2 * 1024 * 1024)], 'draft.md', { type: 'text/plain' })
    const two = selectedFiles([], [full, full], false)
    expect(two[0].mimeType).toBe('text/markdown')
    expect(() => selectedFiles(two, [image], true)).toThrow('总大小超过')
  })
})
