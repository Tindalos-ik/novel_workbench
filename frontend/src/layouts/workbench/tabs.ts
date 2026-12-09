import { createStore } from 'zustand/vanilla'
import { documentKey } from '../../shared/resource'
import type { DocumentRef } from '../../shared/resource'
import { moduleFor } from './modules'
import type { ModuleId } from './modules'

export type Tab = DocumentRef & { title: string }

interface Tabs {
  tabs: Tab[]
  active: Partial<Record<ModuleId, Tab>>
  open: (tab: Tab) => void
  close: (tab: Tab) => void
}

export const createTabs = () => createStore<Tabs>((set) => ({
  tabs: [], active: {},
  open: (tab) => set(({ tabs, active }) => {
    const exists = tabs.some((entry) => documentKey(entry) === documentKey(tab))
    return { tabs: exists ? tabs : [...tabs, tab], active: { ...active, [moduleFor(tab.collection)]: tab } }
  }),
  close: (tab) => set(({ tabs, active }) => {
    const id = documentKey(tab)
    const module = moduleFor(tab.collection)
    const index = tabs.findIndex((entry) => documentKey(entry) === id)
    if (index < 0) return { tabs, active }
    const remaining = tabs.filter((entry) => documentKey(entry) !== id)
    const current = active[module]
    if (!current || documentKey(current) !== id) return { tabs: remaining, active }
    let replacement: Tab | undefined
    for (let i = index + 1; i < tabs.length; i++) {
      if (moduleFor(tabs[i].collection) === module) { replacement = tabs[i]; break }
    }
    if (!replacement) for (let i = index - 1; i >= 0; i--) {
      if (moduleFor(tabs[i].collection) === module) { replacement = tabs[i]; break }
    }
    return { tabs: remaining, active: { ...active, [module]: replacement } }
  }),
}))
