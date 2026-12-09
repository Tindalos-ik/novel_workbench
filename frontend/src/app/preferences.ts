import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export type Theme = 'system' | 'dark' | 'light'
interface Preferences {
  theme: Theme; fontSize: number; lineHeight: number; autosave: boolean
  sidebar: number; inspector: number; sidebarOpen: boolean; inspectorOpen: boolean
  set: (patch: Partial<Omit<Preferences, 'set'>>) => void
}

export const usePreferences = create<Preferences>()(persist((set) => ({
  theme: 'system', fontSize: 17, lineHeight: 1.85, autosave: true,
  sidebar: 250, inspector: 274, sidebarOpen: true, inspectorOpen: false, set,
}), { name: 'novel-workbench-preferences' }))
