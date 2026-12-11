import { expect, it } from 'vitest'
import { createTabs, tabKey } from '../../layouts/workbench/tabs'

it('keeps chapter and Agent selections when colliding definition, run, and artifact tabs close', () => {
  const store = createTabs()
  const id = 'same-id'
  const chapter = { collection: 'chapters', id, title: '章节' } as const
  const agent = { sessionId: id, title: '会话' }
  const definition = { workflow: 'definition', id, title: '同名工作流' } as const
  const run = { workflow: 'run', id, title: definition.title } as const
  const artifact = { workflow: 'artifact', id, title: '草稿' } as const
  for (const tab of [chapter, agent, definition, run, artifact]) store.getState().open(tab)
  expect(store.getState().tabs.map(tabKey)).toEqual(['chapters:same-id', 'agent:same-id', 'definition:same-id', 'run:same-id', 'artifact:same-id'])
  store.getState().close(artifact)
  expect(store.getState().active).toEqual({ chapters: chapter, agent, workflows: run })
  store.getState().close(definition)
  expect(store.getState().active.workflows).toBe(run)
  store.getState().close(run)
  expect(store.getState().active).toMatchObject({ chapters: chapter, agent })
  expect(store.getState().active.workflows).toBeUndefined()
  expect(store.getState().tabs.map(tabKey)).toEqual(['chapters:same-id', 'agent:same-id'])
})
