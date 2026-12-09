import { useEffect, useMemo, useState } from 'react'
import type { CSSProperties } from 'react'
import { useBlocker, useNavigate } from 'react-router-dom'
import { Moon, PanelLeftOpen, PanelRightOpen, Settings2, Sun, X } from 'lucide-react'
import { useStore } from 'zustand'
import { usePreferences } from '../../app/preferences'
import { MarkdownPane } from '../../features/editor/MarkdownPane'
import { countWords } from '../../features/editor/words'
import { explain } from '../../shared/api'
import { usePrompt } from '../../shared/Prompts'
import { documentKey, editorId, kindLabel } from '../../shared/resource'
import type { DocumentRef } from '../../shared/resource'
import type { Collection, ModuleProps, Project, Resource } from '../../shared/workbench'
import { moduleFor, modulePath, modules } from './modules'
import type { ModuleId } from './modules'
import { Inspector, PanelHeading, ResizeHandle, StatusBar } from './Panels'
import { useProjectData } from './projectData'
import { createTabs } from './tabs'
import type { Tab } from './tabs'

function editBody(resource: Resource) { return resource.kind !== 'category' }

export function Workbench({ project, module, settings }: { project: Project; module: ModuleId; settings: () => void }) {
  const navigate = useNavigate()
  const definition = modules.find((item) => item.id === module)!
  const prefs = usePreferences()
  const ask = usePrompt()
  const projectData = useProjectData(project.id)
  const { resources, results, drafts, connection, invalidate } = projectData
  const allDrafts = useStore(drafts.store)
  const [error, setError] = useState('')
  const [session] = useState(createTabs)
  const { tabs, active: selection, open: select, close: closeTab } = useStore(session)
  const selected = selection[module]
  const activeKey = selected && documentKey(selected)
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
      if (Object.keys(drafts.store.getState()).length) { event.preventDefault(); event.returnValue = '' }
    }
    const save = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault()
        if (selected) void drafts.save(selected)
      }
    }
    window.addEventListener('beforeunload', before)
    window.addEventListener('keydown', save)
    return () => { window.removeEventListener('beforeunload', before); window.removeEventListener('keydown', save) }
  }, [drafts, selected])

  const base = '/workbench/' + encodeURIComponent(project.id) + '/'
  const blocker = useBlocker(({ nextLocation }) => !nextLocation.pathname.startsWith(base) && Object.keys(drafts.store.getState()).length > 0)
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    void (async () => {
      if (Object.values(drafts.store.getState()).some((draft) => draft.saving)) {
        setError('正文正在保存，请等待保存结束再切换项目。'); blocker.reset(); return
      }
      const answer = await ask({ title: '有未保存的正文', description: '离开当前项目会丢弃其未保存草稿。', action: '丢弃并离开', danger: true })
      if (answer && !Object.values(drafts.store.getState()).some((draft) => draft.saving)) blocker.proceed()
      else blocker.reset()
    })()
  }, [ask, blocker, drafts])

  function open(collection: Collection, id: string) {
    const entry = projectData.find({ collection, id })
    select({ collection, id, title: entry?.title ?? '文档' })
    const target = moduleFor(collection)
    if (target !== module) void navigate(modulePath(project.id, target), { flushSync: true })
  }
  async function close(tab: Tab) {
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
    const tab = tabs.find((entry) => documentKey(entry) === documentKey(ref))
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

  const props: ModuleProps = { project, collection: module, resources, active, open, create: projectData.create, update: projectData.update, remove }
  const details = display && active && <definition.Details {...props} collection={selected!.collection} key={activeKey} />
  const loading = definition.collections.some((collection) => results[collection].isPending)
  const failures = definition.collections.flatMap((collection) => results[collection].isError ? [results[collection].error] : [])
  const wordCount = display && selected ? wordsFor(selected.collection, display) : 0
  const status = currentDraft?.remote !== undefined ? '文件冲突' : currentDraft?.saving ? '正在保存…' : currentDraft?.error ? '保存失败'
    : currentDraft ? prefs.autosave ? '未保存 · 等待自动保存' : '未保存' : active ? '已保存' : undefined
  const inspector = prefs.inspectorOpen && !!display
  const paneStyles = { '--sidebar-width': prefs.sidebar + 'px', '--inspector-width': prefs.inspector + 'px' } as CSSProperties
  const parentId = display?.parent_id
  const parent = parentId ? (module === 'chapters' ? resources.volumes : resources[module]).find((item) => item.id === parentId) : undefined
  const dark = prefs.theme === 'dark' || (prefs.theme === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches)

  return <>
    <div className="workbench" style={paneStyles}>
      <nav className="activity-bar" aria-label="工作台模块">
        <div className="activity-group">{modules.map(({ id, label, icon: Icon }) => <button type="button" className={'activity-button' + (module === id ? ' active' : '')}
          key={id} title={label} aria-label={label} aria-current={module === id ? 'page' : undefined} onClick={() => {
            if (!prefs.sidebarOpen) prefs.set({ sidebarOpen: true })
            void navigate(modulePath(project.id, id))
          }}><Icon size={20} strokeWidth={1.65} /></button>)}</div>
        <div className="activity-group activity-bottom">
          <button type="button" className="activity-button" aria-label="切换主题" title="切换主题" onClick={() => prefs.set({ theme: dark ? 'light' : 'dark' })}>{dark ? <Sun size={19} /> : <Moon size={19} />}</button>
          <button type="button" className="activity-button" aria-label="设置" title="设置" onClick={settings}><Settings2 size={20} /></button>
        </div>
      </nav>
      {prefs.sidebarOpen && <><aside className="work-sidebar" aria-label="资源侧边栏">
        <PanelHeading side="left" title={definition.label} close={() => prefs.set({ sidebarOpen: false })} />
        <div className="sidebar-scroll">{loading ? <p className="sidebar-empty" role="status">正在读取本地资源…</p>
          : <definition.Sidebar key={module} {...props} wordsFor={wordsFor} />}</div>
      </aside><ResizeHandle side="left" value={prefs.sidebar} update={(sidebar) => prefs.set({ sidebar })} /></>}
      <main className="work-main" aria-label="文档工作区">
        <div className="tab-bar">
          {!prefs.sidebarOpen && <button type="button" className="icon-button panel-toggle" aria-label="展开资源侧边栏" title="展开资源侧边栏" onClick={() => prefs.set({ sidebarOpen: true })}><PanelLeftOpen size={17} /></button>}
          <nav className="tabs-scroll" aria-label="已打开的文档">
            {tabs.map((tab) => {
              const key = documentKey(tab)
              const title = resources[tab.collection].find((item) => item.id === tab.id)?.title ?? allDrafts[key]?.base.title ?? tab.title
              return <div key={key} className={'document-tab' + (key === activeKey ? ' current' : '')}>
                <button type="button" className="tab-label" title={title} aria-current={key === activeKey ? 'page' : undefined} onClick={() => open(tab.collection, tab.id)}>
                  {allDrafts[key] && <span title="未保存" aria-label="未保存" className="unsaved-dot" />}{title}
                </button>
                <button type="button" className="icon-button tab-close" aria-label={'关闭：' + title} onClick={() => void close({ ...tab, title })}><X size={14} /></button>
              </div>
            })}
          </nav>
          {display && !inspector && <button type="button" className="icon-button panel-toggle" aria-label="展开文档属性" title="展开文档属性" onClick={() => prefs.set({ inspectorOpen: true })}><PanelRightOpen size={17} /></button>}
        </div>
        {error && <div className="workspace-error" role="alert">{error}<button className="icon-button" aria-label="关闭错误提示" onClick={() => setError('')}><X size={16} /></button></div>}
        {failures.length > 0 && <div className="workspace-error" role="alert"><span>{explain(failures[0])}</span><button type="button" onClick={() => void invalidate()}>重新读取</button></div>}
        {display && <header className="document-heading"><span>{kindLabel[display.kind]}</span><h1>{display.title}</h1></header>}
        {display && !definition.split && details}
        <div className={'document-area' + (definition.split && active ? ' with-details' : '')}>
          <div className="editor-stack" hidden={!!display && !editBody(display)}>
            {!display && <div className="workspace-empty">
              <definition.icon size={30} strokeWidth={1.3} /><h1>{selected ? '无法读取此文档' : definition.label}</h1>
              <p>{selected ? '文档可能已从磁盘删除，或资源仍在读取。' : '在左侧选择或新建资源以开始。'}</p>
            </div>}
            {tabs.map((tab) => {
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
