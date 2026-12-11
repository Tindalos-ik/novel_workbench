import { createStore } from 'zustand/vanilla'
import { documentKey } from '../../shared/resource'
import type { DocumentRef } from '../../shared/resource'
import { moduleFor } from './modules'
import type { ModuleId } from './modules'
import type { WorkflowTab } from '../../features/workflows/Workspace'

export type DocumentTab = DocumentRef & { title: string }
export type AgentTab = { sessionId: string; title: string }
export type Tab = DocumentTab | AgentTab | WorkflowTab

export const tabKey = (tab: Tab) => 'sessionId' in tab ? `agent:${tab.sessionId}` : 'workflow' in tab ? `${tab.workflow}:${tab.id}` : documentKey(tab)
const tabModule = (tab: Tab) => 'sessionId' in tab ? 'agent' : 'workflow' in tab ? 'workflows' : moduleFor(tab.collection)

interface Tabs {
  tabs: Tab[]
  active: Partial<Record<ModuleId, Tab>>
  open: (tab: Tab) => void
  close: (tab: Tab) => void
}

export const createTabs = () => createStore<Tabs>((set) => ({
  tabs: [], active: {},
  open: (tab) => set(({ tabs, active }) => {
    const key = tabKey(tab)
    const existing = tabs.find(entry => tabKey(entry) === key)
    const module = tabModule(tab)
    if (existing?.title === tab.title && active[module] === existing) return { tabs, active }
    return {
      tabs: !existing ? [...tabs, tab] : existing.title === tab.title ? tabs : tabs.map(entry => entry === existing ? tab : entry),
      active: { ...active, [module]: existing?.title === tab.title ? existing : tab },
    }
  }),
  close: (tab) => set(({ tabs, active }) => {
    const id = tabKey(tab)
    const module = tabModule(tab)
    const index = tabs.findIndex((entry) => tabKey(entry) === id)
    if (index < 0) return { tabs, active }
    const remaining = tabs.filter((entry) => tabKey(entry) !== id)
    const current = active[module]
    if (!current || tabKey(current) !== id) return { tabs: remaining, active }
    let replacement: Tab | undefined
    for (let i = index + 1; i < tabs.length; i++) {
      if (tabModule(tabs[i]) === module) { replacement = tabs[i]; break }
    }
    if (!replacement) for (let i = index - 1; i >= 0; i--) {
      if (tabModule(tabs[i]) === module) { replacement = tabs[i]; break }
    }
    return { tabs: remaining, active: { ...active, [module]: replacement } }
  }),
}))
