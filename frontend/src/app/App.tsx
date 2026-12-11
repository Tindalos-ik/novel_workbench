import { useLayoutEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useMatch, useNavigate } from 'react-router-dom'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import { BookOpenText, ChevronDown, FolderOpen, Pencil, Plus, Settings2 } from 'lucide-react'
import { explain, projects } from '../shared/api'
import type { Project } from '../shared/workbench'
import { ProjectDialog } from '../features/projects/ProjectDialog'
import type { ProjectMode } from '../features/projects/ProjectDialog'
import { Settings, useApplyTheme } from '../features/settings/Settings'
import { Workbench } from '../layouts/workbench/Workbench'
import { modulePath, modules } from '../layouts/workbench/modules'

import { recentProjectsKey as recentKey } from '../layouts/workbench/sync'

export function App() {
  useApplyTheme()
  const route = useMatch('/workbench/:project/:module')
  const navigate = useNavigate()
  const client = useQueryClient()
  const recent = useQuery({ queryKey: recentKey, queryFn: ({ signal }) => projects.recent(signal) })
  const [opened, setOpened] = useState<Record<string, Project>>({})
  const id = route?.params.project
  const recentProject = id ? recent.data?.find((entry) => entry.id === id) : undefined
  const project = recentProject ?? (id ? opened[id] : undefined)
  useLayoutEffect(() => {
    if (recentProject) setOpened((previous) => previous[recentProject.id] === recentProject
      ? previous : { ...previous, [recentProject.id]: recentProject })
  }, [recentProject])
  const pathModule = route?.params.module
  const module = pathModule === 'agent' || pathModule === 'workflows' ? pathModule : modules.find((entry) => entry.id === pathModule)?.id ?? 'chapters'
  const [dialog, setDialog] = useState<ProjectMode | 'settings' | 'agent-settings' | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const busy = recent.isPending || pending
  const choose = (mode: ProjectMode | 'settings' | 'agent-settings') => { setError(''); setDialog(mode) }

  function complete(entry: Project, edit = false) {
    setDialog(null)
    setOpened((previous) => ({ ...previous, [entry.id]: entry }))
    client.setQueryData<Project[]>(recentKey, (previous = []) => edit
      ? previous.map((item) => item.id === entry.id ? entry : item)
      : [entry, ...previous.filter((item) => item.id !== entry.id)])
    if (!edit) void navigate(modulePath(entry.id, project?.id === entry.id ? module : undefined))
    void client.invalidateQueries({ queryKey: recentKey })
  }
  async function open(entry: Project) {
    if (pending || project?.id === entry.id) return
    setPending(true); setError('')
    try { complete(await projects.open(entry.path)) }
    catch (failure) { setError(explain(failure)) }
    finally { setPending(false) }
  }

  return <div className="app-shell">
    <header className="title-bar">
      <button type="button" className="brand" title="返回项目首页" onClick={() => void navigate('/')}><BookOpenText size={20} /><span>小说工作台</span></button>
      <Dropdown.Root>
        <Dropdown.Trigger asChild><button type="button" className="project-menu" aria-label="切换项目" title={project?.path}><span>{project?.title ?? '未打开项目'}</span><ChevronDown size={15} /></button></Dropdown.Trigger>
        <Dropdown.Portal><Dropdown.Content className="menu-content project-dropdown" align="start" sideOffset={6}>
          <Dropdown.Label className="menu-label">最近打开的项目</Dropdown.Label>
          {recent.data?.map((entry) => <Dropdown.Item key={entry.id} className="menu-item" disabled={pending || entry.id === project?.id} onSelect={() => void open(entry)} title={entry.path}>{entry.title}</Dropdown.Item>)}
          {!recent.data?.length && <Dropdown.Label className="menu-label">暂无记录</Dropdown.Label>}
          {project && <><Dropdown.Separator className="menu-divider" /><Dropdown.Item className="menu-item" onSelect={() => choose('edit')}><Pencil size={14} /> 编辑项目信息</Dropdown.Item></>}
        </Dropdown.Content></Dropdown.Portal>
      </Dropdown.Root>
      <div className="title-actions">
        <button type="button" className="compact-button" onClick={() => choose('create')} disabled={pending}><Plus size={16} /><span>创建项目</span></button>
        <button type="button" className="compact-button" onClick={() => choose('open')} disabled={pending}><FolderOpen size={16} /><span>打开项目</span></button>
        {!project && <button type="button" className="icon-button" aria-label="设置" title="设置" onClick={() => choose('settings')}><Settings2 size={17} /></button>}
      </div>
    </header>
    {error && <div className="workspace-error" role="alert">{error}</div>}
    {project && !recentProject && recent.isSuccess && <div className="workspace-error" role="alert">
      <span>项目目录或配置暂不可读，当前草稿仍保留。</span><button type="button" onClick={() => void recent.refetch()}>重新检查项目</button>
    </div>}
    {project ? <Workbench key={project.id} project={project} module={module} settings={agent => choose(agent ? 'agent-settings' : 'settings')} /> : <main className="welcome">
      <div className="welcome-inner">
        <BookOpenText size={34} strokeWidth={1.3} className="welcome-icon" /><h1>开始写作</h1>
        <p>创建小说项目，或从本机打开已有项目。小说内容始终保存在你的项目目录中。</p>
        <div className="welcome-actions"><button type="button" className="primary-button" onClick={() => choose('create')}><Plus size={16} /> 创建小说项目</button>
          <button type="button" onClick={() => choose('open')}><FolderOpen size={16} /> 打开小说项目</button></div>
        <section className="recent-projects" aria-label="最近使用"><h2>最近使用</h2>
          {busy ? <p role="status">正在读取项目…</p> : recent.isError ? <div className="error-text" role="alert">{explain(recent.error)} <button type="button" onClick={() => void recent.refetch()}>重试</button></div>
            : !recent.data?.length ? <p>暂无最近使用的项目。</p> : <ul>{recent.data.map((entry) => <li key={entry.id}>
              <button type="button" onClick={() => void open(entry)}><strong>{entry.title}</strong><span>{entry.path}</span></button>
            </li>)}</ul>}
          {route && !busy && !recent.isError && <p role="alert">未找到指定项目，请从本机重新打开。</p>}
        </section>
      </div>
    </main>}
    {(dialog === 'settings' || dialog === 'agent-settings') && <Settings project={project?.id} startAgent={dialog === 'agent-settings'} close={() => setDialog(null)} />}
    {dialog && dialog !== 'settings' && dialog !== 'agent-settings' && <ProjectDialog mode={dialog} project={project} close={() => setDialog(null)} complete={(entry) => complete(entry, dialog === 'edit')} />}
  </div>
}
