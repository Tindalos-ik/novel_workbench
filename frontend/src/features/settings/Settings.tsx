import { useEffect, useState } from 'react'
import { usePreferences } from '../../app/preferences'
import type { Theme } from '../../app/preferences'
import { Modal } from '../../shared/Prompts'
import { AgentSettings } from '../agent/Settings'
import '../agent/agent.css'

export function useApplyTheme() {
  const theme = usePreferences((state) => state.theme)
  useEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const apply = () => { document.documentElement.dataset.theme = theme === 'system' ? (media.matches ? 'dark' : 'light') : theme }
    apply()
    media.addEventListener('change', apply)
    return () => media.removeEventListener('change', apply)
  }, [theme])
}

export function Settings({ close, project, startAgent = false }: { close: () => void; project?: string; startAgent?: boolean }) {
  const { theme, fontSize, lineHeight, autosave, set } = usePreferences()
  const [agent, showAgent] = useState(startAgent)
  return <Modal title="工作台设置" close={close}>
    <div className="agent-toolbar settings-navigation" role="group" aria-label="设置页面">
      <button type="button" aria-pressed={!agent} onClick={() => showAgent(false)}>编辑器设置</button>
      <button type="button" aria-pressed={agent} onClick={() => showAgent(true)}>Agent 设置</button>
    </div>
    {agent ? <AgentSettings project={project} /> :
    <div className="dialog-form">
      <label>主题<select value={theme} onChange={(event) => set({ theme: event.target.value as Theme })}>
        <option value="system">跟随系统</option><option value="dark">深色</option><option value="light">浅色</option>
      </select></label>
      <label>正文字号：{fontSize} 像素<input type="range" min={13} max={28} value={fontSize} onChange={(event) => set({ fontSize: event.target.valueAsNumber })} /></label>
      <label>正文行高：{lineHeight.toFixed(2)}<input type="range" min={1.25} max={2.5} step={0.05} value={lineHeight} onChange={(event) => set({ lineHeight: event.target.valueAsNumber })} /></label>
      <label className="inline-check"><input type="checkbox" checked={autosave} onChange={(event) => set({ autosave: event.target.checked })} />自动保存正文</label>
    </div>}
  </Modal>
}
