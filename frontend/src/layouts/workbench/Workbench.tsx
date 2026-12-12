import { useCallback, useEffect, useMemo, useState } from 'react'
import type { CSSProperties } from 'react'
import { useBlocker, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Moon, PanelLeftOpen, PanelRightOpen, Settings2, Sun, X } from 'lucide-react'
import { useStore } from 'zustand'
import { usePreferences } from '../../app/preferences'
import { agent, sessionKey, sessionsKey } from '../../features/agent/api'
import type { Session } from '../../features/agent/api'
import { AgentSidebar } from '../../features/agent/Sidebar'
import { AgentChat } from '../../features/agent/Chat'
import { emptyDraft } from '../../features/agent/Composer'
import type { Draft } from '../../features/agent/Composer'
import { roleQueryOptions } from '../../features/roles/api'
import type { Role, RoleDraft } from '../../features/roles/api'
import { RoleEditor } from '../../features/roles/RoleEditor'
import { RoleLaunch } from '../../features/roles/RoleLaunch'
import { RoleList } from '../../features/roles/RoleList'
import { SkillEditor } from '../../features/roles/SkillEditor'
import type { RoleLaunchSource } from '../../features/roles/launch'
import { MarkdownPane } from '../../features/editor/MarkdownPane'
import { countWords } from '../../features/editor/words'
import { useWorkflowData, WorkflowNotifications, WorkflowPane, WorkflowSidebar } from '../../features/workflows/Workspace'
import type { WorkflowTab } from '../../features/workflows/Workspace'
import type { DraftStatus } from '../../features/workflows/Editor'
import { statusLabel } from '../../features/workflows/model'
import { explain } from '../../shared/api'
import { usePrompt } from '../../shared/Prompts'
import { documentKey, editorId, kindLabel } from '../../shared/resource'
import type { DocumentRef } from '../../shared/resource'
import type { Collection, ModuleProps, Project, Resource } from '../../shared/workbench'
import { agentModule, moduleFor, modulePath, modules, workflowModule } from './modules'
import type { ModuleId } from './modules'
import { Inspector, PanelHeading, ResizeHandle, StatusBar } from './Panels'
import { useProjectData } from './projectData'
import { createTabs, tabKey } from './tabs'
import type { AgentTab, RoleTab, SkillTab, Tab } from './tabs'

function editBody(resource: Resource) { return resource.kind !== 'category' }

const activity = [...modules, agentModule, workflowModule]
function agentPath(project: string, tab?: Tab) {
  const base = modulePath(project, 'agent')
  if (tab && 'sessionId' in tab) return `${base}?session=${encodeURIComponent(tab.sessionId)}`
  if (tab && 'roleTab' in tab) return `${base}?${tab.roleTab}=${encodeURIComponent(tab.id)}`
  if (tab && 'skillId' in tab) return `${base}?skill=${encodeURIComponent(tab.skillId)}`
  return base
}

function RoleWorkspacePane({ tab, project, visible, draftState, saved, launch, openSkill, rename }: {
  tab: RoleTab | SkillTab; project: string; visible: boolean
  draftState: (key: string, state?: DraftStatus) => void; saved: (tab: RoleTab, role: Role) => void
  launch: (source: RoleLaunchSource) => void; openSkill: (id: string) => void; rename: (tab: RoleTab, title: string) => void
}) {
  const key = tabKey(tab)
  const roleId = 'roleTab' in tab && tab.roleTab === 'role' ? tab.id : undefined
  const role = useQuery({ ...roleQueryOptions(roleId ?? ''), enabled: !!roleId }).data
  const updateDraft = useCallback((state?: DraftStatus) => draftState(key, state), [draftState, key])
  useEffect(() => {
    if (role && 'roleTab' in tab && role.name !== tab.title) rename(tab, role.name)
  }, [rename, role, tab])
  return <div className="agent-role-pane" hidden={!visible}>
    {'skillId' in tab ? <SkillEditor skillId={tab.skillId} onDraftState={updateDraft} />
      : <RoleEditor roleId={roleId} initialDraft={tab.initialDraft} projectId={project}
        onSaved={role => saved(tab, role)} onLaunch={launch} onDraftState={updateDraft} onOpenSkill={openSkill} />}
  </div>
}

export function Workbench({ project, module, settings }: { project: Project; module: ModuleId; settings: (agent?: boolean) => void }) {
  const navigate = useNavigate()
  const [search] = useSearchParams()
  const client = useQueryClient()
  const inAgent = module === 'agent'
  const inWorkflow = module === 'workflows'
  const workflow = useWorkflowData(project.id, inWorkflow)
  const definition = modules.find((item) => item.id === module) ?? modules[0]
  const prefs = usePreferences()
  const ask = usePrompt()
  const projectData = useProjectData(project.id)
  const { resources, results, drafts, connection, invalidate } = projectData
  const allDrafts = useStore(drafts.store)
  const [error, setError] = useState('')
  const [tabDrafts, setTabDrafts] = useState<Record<string, DraftStatus>>({})
  const [launch, setLaunch] = useState<RoleLaunchSource | null>(null)
  const draftState = useCallback((key: string, state?: DraftStatus) => {
    setTabDrafts(previous => {
      if (previous[key] === state) return previous
      if (state) return { ...previous, [key]: state }
      const next = { ...previous }; delete next[key]; return next
    })
  }, [])
  const [session] = useState(createTabs)
  const [agentDrafts] = useState(() => new Map<string, Draft>())
  const { tabs, active: selection, open: select, close: closeTab, replaceRole } = useStore(session)
  const roleId = inAgent ? search.get('role') : null
  const roleDraftId = inAgent ? search.get('roleDraft') : null
  const skillId = inAgent ? search.get('skill') : null
  const agentKey = roleId ? `role:${roleId}` : roleDraftId ? `roleDraft:${roleDraftId}` : skillId ? `skill:${skillId}` : undefined
  const rolePane = agentKey && tabs.some(tab => tabKey(tab) === agentKey)
  const rolesHome = inAgent && (search.has('roles') || (!!roleDraftId && !rolePane))
  const agentId = inAgent && !agentKey && !rolesHome ? search.get('session') ?? '' : ''
  const agentSession = useQuery({ queryKey: sessionKey(project.id, agentId), queryFn: ({ signal }) => agent.session(project.id, agentId, signal), enabled: !!agentId, retry: false })
  useEffect(() => {
    if (agentSession.data) select({ sessionId: agentSession.data.id, title: agentSession.data.title })
  }, [agentSession.data, select])
  useEffect(() => {
    if (!rolePane && roleId) select({ roleTab: 'role', id: roleId, title: '角色定义' })
    else if (!rolePane && skillId) select({ skillId, title: `Skill：${skillId}` })
  }, [roleId, rolePane, select, skillId])
  const chosen = inAgent ? undefined : selection[module]
  const selected = chosen && 'collection' in chosen ? chosen : undefined
  const workflowTab = chosen && 'workflow' in chosen ? chosen : undefined
  const activeKey = agentKey ?? (agentId ? tabKey({ sessionId: agentId, title: '' }) : chosen && tabKey(chosen))
  const active = selected ? resources[selected.collection].find((item) => item.id === selected.id) ?? null : null
  const currentDraft = activeKey ? allDrafts[activeKey] : undefined
  const display = active ?? currentDraft?.base ?? null
  const counts = useMemo(() => Object.fromEntries(Object.entries(allDrafts).map(([key, draft]) => [key, countWords(draft.body)])), [allDrafts])
  const wordsFor = (collection: Collection, resource: Resource) => counts[documentKey({ collection, id: resource.id })] ?? resource.words

  useEffect(() => {
    drafts.setAutosave(prefs.autosave)
    return () => drafts.setAutosave(false)
  }, [drafts, prefs.autosave])
  useEffect(() => {
    for (const draft of Object.values(drafts.store.getState())) {
      const { collection, id } = draft.ref
      const latest = results[collection]
      if (latest.isSuccess) drafts.observe(draft.ref, latest.data.find((item) => item.id === id) ?? null)
    }
  }, [drafts, results])
  useEffect(() => {
    const before = (event: BeforeUnloadEvent) => {
      if (Object.keys(drafts.store.getState()).length || Object.keys(tabDrafts).length) { event.preventDefault(); event.returnValue = '' }
    }
    const save = (event: KeyboardEvent) => {
      if (!inWorkflow && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault()
        if (selected) void drafts.save(selected)
      }
    }
    window.addEventListener('beforeunload', before)
    window.addEventListener('keydown', save)
    return () => { window.removeEventListener('beforeunload', before); window.removeEventListener('keydown', save) }
  }, [drafts, inWorkflow, selected, tabDrafts])

  const base = '/workbench/' + encodeURIComponent(project.id) + '/'
  const blocker = useBlocker(({ nextLocation }) => !nextLocation.pathname.startsWith(base) && (Object.keys(drafts.store.getState()).length > 0 || Object.keys(tabDrafts).length > 0))
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    void (async () => {
      if (Object.values(drafts.store.getState()).some((draft) => draft.saving) || Object.values(tabDrafts).includes('saving')) {
        setError('有内容正在提交，请等待操作完成再切换项目。'); blocker.reset(); return
      }
      const answer = await ask({ title: '有未保存的内容', description: '离开当前项目会丢弃其未保存草稿。', action: '丢弃并离开', danger: true })
      if (answer && !Object.values(drafts.store.getState()).some((draft) => draft.saving)) blocker.proceed()
      else blocker.reset()
    })()
  }, [ask, blocker, drafts, tabDrafts])

  function open(collection: Collection, id: string) {
    const entry = projectData.find({ collection, id })
    select({ collection, id, title: entry?.title ?? '文档' })
    const target = moduleFor(collection)
    if (target !== module) void navigate(modulePath(project.id, target), { flushSync: true })
  }
  function openWorkflow(tab: WorkflowTab) {
    select(tab)
    if (!inWorkflow) void navigate(modulePath(project.id, 'workflows'))
  }
  function openAgentTab(tab: AgentTab | RoleTab | SkillTab) {
    select(tab)
    void navigate(agentPath(project.id, tab))
  }
  function openWorkflowSession(sid: string) {
    openAgentTab({ sessionId: sid, title: '工作流 Agent 会话' })
  }
  function openSession(entry: Session) {
    client.setQueryData(sessionKey(project.id, entry.id), entry)
    const tab = { sessionId: entry.id, title: entry.title }
    if (entry.id === agentId) select(tab)
    else openAgentTab(tab)
  }
  function openRole(id: string, title?: string) {
    const tab = tabs.find(entry => 'roleTab' in entry && entry.roleTab === 'role' && entry.id === id)
    openAgentTab(tab && 'roleTab' in tab ? tab : { roleTab: 'role', id, title: title ?? '角色定义' })
  }
  function newRole(initialDraft?: RoleDraft) {
    openAgentTab({ roleTab: 'roleDraft', id: crypto.randomUUID(), title: initialDraft?.name || '新建角色', initialDraft })
  }
  const renameRoleTab = useCallback((tab: RoleTab, title: string) => replaceRole(tab, { ...tab, title }), [replaceRole])
  function roleSaved(tab: RoleTab, role: Role) {
    const next: RoleTab = { roleTab: 'role', id: role.id, title: role.name }
    replaceRole(tab, next)
    if (tab.roleTab === 'roleDraft' && activeKey === tabKey(tab)) void navigate(agentPath(project.id, next), { replace: true })
  }
  function closeSession(sid: string) {
    agentDrafts.delete(sid)
    closeTab({ sessionId: sid, title: '' })
    if (agentId !== sid) return
    const replacement = session.getState().active.agent
    void navigate(agentPath(project.id, replacement), { replace: true })
  }
  async function close(tab: Tab) {
    if ('sessionId' in tab) { closeSession(tab.sessionId); return }
    if (!('collection' in tab)) {
      const key = tabKey(tab)
      const state = tabDrafts[key]
      const isWorkflowTab = 'workflow' in tab
      if (state === 'saving') {
        setError(isWorkflowTab ? '工作流操作正在提交，请完成后再关闭。' : '正在保存，请完成后再关闭标签。')
        return
      }
      if (state === 'dirty' && !await ask({
        title: isWorkflowTab ? '关闭未保存的工作流标签？' : `关闭未保存的「${tab.title}」？`,
        description: '关闭此标签将丢弃该标签的本地编辑。', action: '丢弃并关闭', danger: true,
      })) return
      closeTab(tab)
      if (key === agentKey) {
        const replacement = session.getState().active.agent
        void navigate(replacement ? agentPath(project.id, replacement) : `${agentPath(project.id)}?roles=1`, { replace: true })
      }
      return
    }
    const draft = drafts.get(tab)
    if (draft?.saving) { setError('正在保存正文，请稍后再关闭。'); return }
    if (draft && !await ask({ title: '关闭未保存的文档？', description: '关闭「' + tab.title + '」将丢弃当前草稿。', action: '丢弃并关闭', danger: true })) return
    if (drafts.get(tab)?.saving) { setError('正在保存正文，请稍后再关闭。'); return }
    drafts.discard(tab); closeTab(tab)
  }
  async function remove(collection: Collection, resource: Resource) {
    const ref = { collection, id: resource.id }
    const draft = drafts.get(ref)
    if (draft?.saving) throw new Error('正在保存正文，请稍后再删除。')
    if (!await ask({
      title: '删除「' + resource.title + '」？',
      description: (draft ? '本次删除也会丢弃未保存的草稿。' : '这会删除磁盘上的资源，无法撤销。') + '如果其他资源仍引用它，删除会被拒绝。',
      action: '删除', danger: true,
    })) return
    const tab = tabs.find((entry) => tabKey(entry) === documentKey(ref))
    await projectData.remove(collection, resource)
    if (tab) closeTab(tab)
  }
  async function resolve(ref: DocumentRef, overwrite: boolean) {
    const draft = drafts.get(ref)
    if (!draft || draft.saving || draft.remote === undefined) return
    const answer = await ask({
      title: overwrite ? '用草稿覆盖磁盘正文？' : '丢弃当前草稿？',
      description: overwrite ? '仅覆盖正文，保留磁盘上的其他字段。若磁盘再次变化，本次保存会停止。' : '当前草稿将被丢弃，并显示最新的磁盘内容。',
      action: overwrite ? '确认覆盖' : '确认丢弃', danger: true,
    })
    if (!answer) return
    if (!overwrite) drafts.discard(ref)
    else if (draft.remote && drafts.get(ref)?.remote?.version === draft.remote.version) await drafts.save(ref, draft.remote.version)
    else setError('磁盘文件再次改变，请确认最新冲突后重试。')
  }

  const props: ModuleProps = { project, collection: definition.id, resources, active, open, create: projectData.create, update: projectData.update, remove }
  const details = display && active && <definition.Details {...props} collection={selected!.collection} key={activeKey} />
  const loading = definition.collections.some((collection) => results[collection].isPending)
  const failures = definition.collections.flatMap((collection) => results[collection].isError ? [results[collection].error] : [])
  const wordCount = display && selected ? wordsFor(selected.collection, display) : 0
  const status = currentDraft?.remote !== undefined ? '文件冲突' : currentDraft?.saving ? '正在保存…' : currentDraft?.error ? '保存失败'
    : currentDraft ? prefs.autosave ? '未保存 · 等待自动保存' : '未保存' : active ? '已保存' : undefined
  const inspector = prefs.inspectorOpen && !!display
  const paneStyles = { '--sidebar-width': prefs.sidebar + 'px', '--inspector-width': prefs.inspector + 'px' } as CSSProperties
  const parentId = display?.parent_id
  const parent = parentId ? (module === 'chapters' ? resources.volumes : resources[definition.id]).find((item) => item.id === parentId) : undefined
  const dark = prefs.theme === 'dark' || (prefs.theme === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches)

  return <>
    <div className="workbench" style={paneStyles}>
      <nav className="activity-bar" aria-label="工作台模块">
        <div className="activity-group">{activity.map(({ id, label, icon: Icon }) => <button type="button" className={'activity-button' + (module === id ? ' active' : '')}
          key={id} title={label} aria-label={label} aria-current={module === id ? 'page' : undefined} onClick={() => {
            if (!prefs.sidebarOpen) prefs.set({ sidebarOpen: true })
            const recent = selection.agent
            if (id !== module) void navigate(id === 'agent' ? agentPath(project.id, recent) : modulePath(project.id, id))
          }}><Icon size={20} strokeWidth={1.65} />{id === 'workflows' && workflow.alerts.length > 0 && <span className="wf-activity-dot" aria-label={`${workflow.alerts.length} 条工作流通知`} />}</button>)}</div>
        <div className="activity-group activity-bottom">
          <button type="button" className="activity-button" aria-label="切换主题" title="切换主题" onClick={() => prefs.set({ theme: dark ? 'light' : 'dark' })}>{dark ? <Sun size={19} /> : <Moon size={19} />}</button>
          <button type="button" className="activity-button" aria-label="设置" title="设置" onClick={() => settings()}><Settings2 size={20} /></button>
        </div>
      </nav>
      {prefs.sidebarOpen && <><aside className="work-sidebar" aria-label={inAgent ? 'Agent 会话侧边栏' : inWorkflow ? '工作流侧边栏' : '资源侧边栏'}>
        <PanelHeading side="left" title={inAgent ? agentModule.label : inWorkflow ? workflowModule.label : definition.label} close={() => prefs.set({ sidebarOpen: false })} />
        <div className="sidebar-scroll">{inAgent ? <AgentSidebar project={project.id} active={agentId} rolesActive={rolesHome || !!roleId || !!roleDraftId}
          open={openSession} removed={closeSession} settings={() => settings(true)} manageRoles={() => void navigate(`${agentPath(project.id)}?roles=1`)} useRole={() => setLaunch({})} />
          : inWorkflow ? <WorkflowSidebar project={project} data={workflow} resources={resources} active={workflowTab} open={openWorkflow} removed={closeTab} isDirty={tab => !!tabDrafts[tabKey(tab)]} />
          : loading ? <p className="sidebar-empty" role="status">正在读取本地资源…</p>
          : <definition.Sidebar key={module} {...props} wordsFor={wordsFor} />}</div>
      </aside><ResizeHandle side="left" value={prefs.sidebar} update={(sidebar) => prefs.set({ sidebar })} /></>}
      <main className="work-main" aria-label={inAgent ? (rolesHome || agentKey ? 'Agent 角色工作区' : 'Agent 聊天工作区') : inWorkflow ? '工作流工作区' : '文档工作区'}>
        <div className="tab-bar">
          {!prefs.sidebarOpen && <button type="button" className="icon-button panel-toggle" aria-label="展开资源侧边栏" title="展开资源侧边栏" onClick={() => prefs.set({ sidebarOpen: true })}><PanelLeftOpen size={17} /></button>}
          <nav className="tabs-scroll" aria-label="已打开的文档">
            {tabs.map((tab) => {
              const key = tabKey(tab)
              const title = 'sessionId' in tab || 'roleTab' in tab || 'skillId' in tab ? tab.title : 'workflow' in tab
                ? (tab.workflow === 'definition' ? workflow.definitions.data?.find(entry => entry.id === tab.id)?.name
                  : tab.workflow === 'run' ? workflow.observer.data?.find(entry => entry.id === tab.id)?.snapshot.name
                    : workflow.artifacts.data?.find(entry => entry.id === tab.id)?.name) ?? tab.title
                : resources[tab.collection].find((item) => item.id === tab.id)?.title ?? allDrafts[key]?.base.title ?? tab.title
              const runStatus = 'workflow' in tab && tab.workflow === 'run' ? workflow.observer.data?.find(run => run.id === tab.id)?.status : undefined
              return <div key={key} className={'document-tab' + (key === activeKey ? ' current' : '')}>
                <button type="button" className="tab-label" title={title} aria-current={key === activeKey ? 'page' : undefined} onClick={() => {
                  if ('sessionId' in tab || 'roleTab' in tab || 'skillId' in tab) openAgentTab(tab)
                  else if ('workflow' in tab) openWorkflow(tab)
                  else open(tab.collection, tab.id)
                }}>
                  {(allDrafts[key] || tabDrafts[key] === 'dirty') && <span title="未保存" aria-label="未保存" className="unsaved-dot" />}{title}{runStatus && <small className="wf-tab-status"> · {statusLabel(runStatus)}</small>}
                </button>
                <button type="button" className="icon-button tab-close" aria-label={'关闭：' + title} onClick={() => void close({ ...tab, title })}><X size={14} /></button>
              </div>
            })}
          </nav>
          {display && !inspector && <button type="button" className="icon-button panel-toggle" aria-label="展开文档属性" title="展开文档属性" onClick={() => prefs.set({ inspectorOpen: true })}><PanelRightOpen size={17} /></button>}
        </div>
        {error && <div className="workspace-error" role="alert">{error}<button className="icon-button" aria-label="关闭错误提示" onClick={() => setError('')}><X size={16} /></button></div>}
        <WorkflowNotifications data={workflow} open={openWorkflow} />
        {!inAgent && !inWorkflow && failures.length > 0 && <div className="workspace-error" role="alert"><span>{explain(failures[0])}</span><button type="button" onClick={() => void invalidate()}>重新读取</button></div>}
        {rolesHome && <div className="agent-role-pane"><RoleList projectId={project.id} onOpenRole={openRole} onNewRole={newRole}
          onLaunch={role => setLaunch({ roleId: role.id })} /></div>}
        {tabs.map(tab => ('roleTab' in tab || 'skillId' in tab) && <RoleWorkspacePane key={tabKey(tab)} tab={tab} project={project.id}
          visible={inAgent && !rolesHome && tabKey(tab) === activeKey} draftState={draftState} saved={roleSaved} launch={setLaunch}
          openSkill={id => openAgentTab({ skillId: id, title: `Skill：${id}` })} rename={renameRoleTab} />)}
        {inAgent && !rolesHome && !agentKey && (agentSession.data ? <AgentChat key={agentId} session={agentSession.data} onSession={entry => {
          client.setQueryData(sessionKey(project.id, entry.id), entry)
          void client.invalidateQueries({ queryKey: sessionsKey(project.id) })
        }} openSession={openSession} openDocument={open} draftCache={agentDrafts} openRole={openRole} openWorkflow={entry => openWorkflow({ workflow: 'run', id: entry, title: '工作流运行' })} />
          : <div className="workspace-empty"><agentModule.icon size={30} strokeWidth={1.3} /><h1>{agentId ? 'Agent 会话' : 'Agent 工作区'}</h1>
            {agentSession.isError ? <p role="alert">{explain(agentSession.error)} <button type="button" onClick={() => void agentSession.refetch()}>重新读取会话</button></p>
              : <p>{agentId ? '正在读取会话…' : '从左侧新建或选择会话。'}</p>}</div>)}
        {launch && <RoleLaunch project={project.id} source={launch} close={() => setLaunch(null)} opened={(entry, unsent, failure) => {
          if (unsent) agentDrafts.set(entry.id, { ...emptyDraft, text: unsent })
          if (failure) setError(failure)
          void client.invalidateQueries({ queryKey: sessionsKey(project.id) })
          setLaunch(null)
          openSession(entry)
        }} />}
        {inWorkflow && !workflowTab && <div className="workspace-empty"><workflowModule.icon size={30} strokeWidth={1.3} /><h1>工作流</h1><p>从左侧新建或选择工作流，也可查看运行快照与创作产物。</p></div>}
        {tabs.map(tab => {
          if (!('workflow' in tab)) return null
          const key = tabKey(tab), visible = inWorkflow && activeKey === key
          return <div className="wf-tab-pane" key={key} hidden={!visible}><WorkflowPane tab={tab} project={project} data={workflow} resources={resources} dark={dark} visible={visible}
            draftState={draftState} open={openWorkflow} openResource={({ collection, id }) => open(collection, id)} openSession={openWorkflowSession}
            localDirty={ref => !!drafts.get(ref)} /></div>
        })}
        {display && <header className="document-heading"><span>{kindLabel[display.kind]}</span><h1>{display.title}</h1></header>}
        {display && !definition.split && details}
        <div hidden={inAgent || inWorkflow} className={'document-area' + (definition.split && active ? ' with-details' : '')}>
          <div className="editor-stack" hidden={!!display && !editBody(display)}>
            {!display && <div className="workspace-empty">
              <definition.icon size={30} strokeWidth={1.3} /><h1>{selected ? '无法读取此文档' : definition.label}</h1>
              <p>{selected ? '文档可能已从磁盘删除，或资源仍在读取。' : '在左侧选择或新建资源以开始。'}</p>
            </div>}
            {tabs.map((tab) => {
              if (!('collection' in tab)) return null
              const key = documentKey(tab)
              const draft = allDrafts[key]
              const resource = resources[tab.collection].find((item) => item.id === tab.id) ?? draft?.base
              if (!resource || !editBody(resource)) return null
              return <MarkdownPane key={key} id={editorId(tab)} visible={key === activeKey} body={draft?.body ?? resource.body} draft={draft}
                edit={(body) => drafts.edit(tab, resource, body)} save={() => void drafts.save(tab)} loadDisk={() => void resolve(tab, false)} overwrite={() => void resolve(tab, true)} />
            })}
          </div>
          {definition.split && active && <div className="metadata-scroll">{details}</div>}
        </div>
      </main>
      {inspector && <><ResizeHandle side="right" value={prefs.inspector} update={(width) => prefs.set({ inspector: width })} />
        <aside className="work-inspector"><Inspector resource={display} parent={parent} words={wordCount} close={() => prefs.set({ inspectorOpen: false })} /></aside></>}
    </div>
    <StatusBar project={project} active={display} words={wordCount} saveState={status} connection={connection} />
  </>
}
