import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { UseQueryResult } from '@tanstack/react-query'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import { Copy, Ellipsis, FileText, GitBranch, Plus, Search, Trash2, Workflow, X } from 'lucide-react'
import { explain } from '../../shared/api'
import { usePrompt } from '../../shared/Prompts'
import type { Project } from '../../shared/workbench'
import type { ResourceRef } from '../agent/api'
import { providerName } from '../agent/api'
import { workflowKey, workflows } from './api'
import type { Artifact, Definition, Descriptor, Run } from './api'
import { ArtifactView } from './ArtifactView'
import { Editor } from './Editor'
import type { DraftState } from './Editor'
import { refName } from './Fields'
import type { Resources } from './Fields'
import { Badge, RunView } from './RunView'
import { builtinRegistry, hasLegacyResources, isLive, newDefinition, refList, startInputRows, statusLabel, text } from './model'
import './workflows.css'

export type WorkflowTab = { workflow: 'definition' | 'run' | 'artifact'; id: string; title: string }
export interface WorkflowData {
  definitions: UseQueryResult<Definition[]>; templates: UseQueryResult<Definition[]>; registry: UseQueryResult<Descriptor[]>
  observer: UseQueryResult<Run[]>; history: UseQueryResult<Run[]>; artifacts: UseQueryResult<Artifact[]>
  alerts: Run[]; dismiss: (id: string) => void; moreRuns?: () => void; moreArtifacts?: () => void
}
const panels = { definitions: '我的工作流', templates: '工作流模板', active: '正在运行', review: '等待审阅', runs: '执行历史', artifacts: '创作产物' } as const
const runStates = ['pending', 'running', 'waiting_approval', 'waiting_review', 'paused', 'interrupted', 'failed', 'cancelled', 'completed']
const notices = new Set(['completed', 'failed', 'waiting_approval', 'waiting_review'])
const pageSize = 100
export function useWorkflowData(project: string, inWorkflow: boolean): WorkflowData {
  const [runLimit, setRunLimit] = useState(pageSize)
  const [artifactLimit, setArtifactLimit] = useState(pageSize)
  const key = workflowKey(project)
  const definitions = useQuery({ queryKey: [...key, 'definitions'], queryFn: ({ signal }) => workflows.definitions(project, signal), enabled: inWorkflow })
  const registry = useQuery({ queryKey: [...key, 'registry'], queryFn: ({ signal }) => workflows.registry(project, signal), enabled: inWorkflow, staleTime: Infinity })
  const templates = useQuery({ queryKey: [...key, 'templates'], queryFn: ({ signal }) => workflows.templates(project, signal), enabled: inWorkflow, staleTime: Infinity })
  const observer = useQuery({ queryKey: [...key, 'runs', 'recent'], queryFn: ({ signal }) => workflows.runs(project, { limit: pageSize }, signal),
    refetchInterval: query => query.state.status === 'error' ? false : query.state.data?.some(run => isLive(run.status)) ? 4000 : 10000,
    refetchIntervalInBackground: true })
  const history = useQuery({ queryKey: [...key, 'runs', runLimit], enabled: inWorkflow && runLimit > pageSize, queryFn: async ({ signal }) => {
    const rows: Run[] = []
    for (let offset = pageSize; offset < runLimit; offset += pageSize) rows.push(...await workflows.runs(project, { limit: pageSize, offset }, signal))
    return rows
  } })
  const artifacts = useQuery({ queryKey: [...key, 'artifacts', artifactLimit], enabled: inWorkflow, queryFn: async ({ signal }) => {
    const rows: Artifact[] = []
    for (let offset = 0; offset < artifactLimit; offset += pageSize) rows.push(...await workflows.artifacts(project, { limit: pageSize, offset }, signal))
    return rows
  } })
  const seen = useRef(new Map<string, string>())
  const observed = useRef(false)
  const [alerts, setAlerts] = useState<Run[]>([])
  useEffect(() => {
    if (!observer.data) return
    const next: Run[] = []
    for (const run of observer.data) {
      if (hasLegacyResources(run.snapshot)) continue
      const previous = seen.current.get(run.id)
      if (previous !== run.status) {
        if (notices.has(run.status) && (observed.current || run.status === 'waiting_review' || run.status === 'waiting_approval')) next.push(run)
        seen.current.set(run.id, run.status)
      }
    }
    observed.current = true
    if (next.length) setAlerts(old => [...next, ...old.filter(run => !next.some(other => other.id === run.id))].slice(0, 4))
  }, [observer.data])
  return { definitions, registry, templates, observer, history, artifacts, alerts, dismiss: (id: string) => setAlerts(current => current.filter(run => run.id !== id)),
    moreRuns: observer.data?.length === pageSize && (history.data?.length ?? 0) >= runLimit - pageSize ? () => setRunLimit(limit => limit + pageSize) : undefined,
    moreArtifacts: (artifacts.data?.length ?? 0) >= artifactLimit ? () => setArtifactLimit(limit => limit + pageSize) : undefined }
}
export function WorkflowNotifications({ data, open }: { data: WorkflowData; open: (tab: WorkflowTab) => void }) {
  return <div className="wf-notifications" aria-live="polite">{data.alerts.map(run => {
    const error = text(run.error)
    const detail = /额度|quota|rate.limit|429/i.test(error) ? 'Agent 额度或速率受限' : /冲突|conflict/i.test(error) ? '保存冲突' : statusLabel(run.status)
    return <div className="wf-notification" key={run.id}><button type="button" onClick={() => { open({ workflow: 'run', id: run.id, title: run.snapshot.name }); data.dismiss(run.id) }}>
      <strong>{run.snapshot.name}</strong><span>{detail}</span></button><button type="button" className="icon-button" aria-label="关闭运行通知" onClick={() => data.dismiss(run.id)}><X size={15} /></button></div>
  })}</div>
}

function historyProviders(run: Run) {
  const providers = new Set<string>()
  for (const node of run.snapshot.nodes) {
    if (node.type !== 'agent') continue
    let recorded = false
    for (const attempt of run.nodes[node.id]?.attempts ?? []) {
      const id = attempt.metadata?.provider
      if (typeof id !== 'string' || !id.trim() || id.includes('{{')) continue
      providers.add(id)
      recorded = true
    }
    const configured = node.config.provider
    if (!recorded && typeof configured === 'string' && configured.trim() && !configured.includes('{{')) providers.add(configured)
  }
  return providers
}
export function WorkflowSidebar({ project, data, resources, active, open, removed, isDirty }: {
  project: Project; data: WorkflowData; resources: Resources; active?: WorkflowTab; open: (tab: WorkflowTab) => void; removed: (tab: WorkflowTab) => void; isDirty: (tab: WorkflowTab) => boolean
}) {
  const [panel, setPanel] = useState<keyof typeof panels>('definitions')
  const [term, setTerm] = useState('')
  const [category, setCategory] = useState('')
  const [status, setStatus] = useState('')
  const [since, setSince] = useState('')
  const [until, setUntil] = useState('')
  const [provider, setProvider] = useState('')
  const [resourceTerm, setResourceTerm] = useState('')
  const [error, setError] = useState('')
  const client = useQueryClient()
  const ask = usePrompt()
  const key = [...workflowKey(project.id), 'definitions']
  const definitionTab = (entry: Definition): WorkflowTab => ({ workflow: 'definition', id: entry.id, title: entry.name })
  const make = useMutation({ mutationFn: ({ name, source, template }: { name: string; source?: Definition; template: boolean }) => workflows.create(project.id, newDefinition(project.id, name, source, template)),
    onSuccess: entry => { client.setQueryData<Definition[]>(key, previous => [entry, ...(previous ?? [])]); void client.invalidateQueries({ queryKey: key }); setPanel('definitions'); setCategory(''); setTerm(''); open(definitionTab(entry)) }, onError: failure => setError(explain(failure)) })
  const modify = useMutation({ mutationFn: async ({ entry, name }: { entry: Definition; name?: string }) => {
    if (name) return workflows.update(project.id, { ...entry, name })
    await workflows.remove(project.id, entry.id)
    return undefined
  }, onSuccess: (updated, { entry }) => {
    client.setQueryData<Definition[]>(key, previous => previous?.flatMap(item => item.id === entry.id ? updated ? [updated] : [] : [item]))
    void client.invalidateQueries({ queryKey: key })
    if (!updated) removed(definitionTab(entry))
  }, onError: failure => setError(explain(failure)) })
  const busy = make.isPending || modify.isPending
  async function create(source?: Definition, template = false) {
    if (busy || (template && data.templates.isFetching) || (source && hasLegacyResources(source))) return
    setError('')
    const name = await ask({ title: template ? '从模板创建工作流' : source ? '复制工作流' : '新建工作流', field: { label: '工作流名称', initial: source ? template ? source.name : `${source.name} 副本` : undefined }, action: '创建' })
    if (typeof name === 'string') make.mutate({ name, source, template })
  }
  async function change(entry: Definition, remove = false) {
    if (busy) return
    setError('')
    if (isDirty(definitionTab(entry))) { setError('请先保存或关闭此工作流的未保存编辑。'); return }
    const result = await ask(remove ? { title: `删除「${entry.name}」？`, description: '已生成的运行快照与产物不会被删除。', action: '删除定义', danger: true }
      : { title: '重命名工作流', field: { label: '工作流名称', initial: entry.name }, action: '重命名' })
    if (result && !isDirty(definitionTab(entry))) modify.mutate({ entry, name: typeof result === 'string' ? result : undefined })
  }
  const query = term.trim().toLocaleLowerCase()
  const matches = (value: string) => value.toLocaleLowerCase().includes(query)
  const allRuns = Array.from(new Map([...(data.history.data ?? []), ...(data.observer.data ?? [])].map(item => [item.id, item])).values()).sort((a, b) => b.created_at.localeCompare(a.created_at))
  const providers = new Set<string>()
  const running = allRuns.filter(run => (isLive(run.status) || run.status === 'paused') && run.status !== 'waiting_review' && !hasLegacyResources(run.snapshot))
  const reviewing = allRuns.filter(run => run.status === 'waiting_review' && !hasLegacyResources(run.snapshot))
  const history = panel === 'runs' ? allRuns.filter(run => {
    const used = historyProviders(run)
    for (const id of used) providers.add(id)
    if (status && run.status !== status) return false
    if (provider && !used.has(provider)) return false
    const day = new Date(run.created_at).toLocaleDateString('sv-SE')
    if ((since && day < since) || (until && day > until)) return false
    const needle = resourceTerm.trim().toLocaleLowerCase()
    if (!needle) return true
    const refs = [...Object.values(run.inputs).flatMap(refList), ...Object.values(run.nodes).flatMap(node => node.attempts.flatMap(attempt => [...refList(attempt.metadata?.references), ...refList(attempt.metadata?.resources)]))]
    return refs.some(ref => `${refName(resources, ref)} ${ref.id}`.toLocaleLowerCase().includes(needle))
  }) : []
  const defs = panel === 'templates' ? data.templates.data : data.definitions.data
  const categories = [...new Set(defs?.map(entry => entry.category).filter(Boolean))].sort()
  const runRows = (panel === 'active' ? running : panel === 'review' ? reviewing : history).filter(run => matches(run.snapshot.name))
  const definitionRows = defs?.filter(entry => matches(`${entry.name} ${entry.category} ${entry.description}`) && (!category || category === entry.category)) ?? []
  const artifactRows = data.artifacts.data?.filter(entry => matches(`${entry.name} ${entry.type}`)) ?? []
  const list = panel === 'definitions' ? data.definitions : panel === 'templates' ? data.templates : panel === 'artifacts' ? data.artifacts : data.observer
  const total = panel === 'definitions' || panel === 'templates' ? definitionRows.length : panel === 'artifacts' ? artifactRows.length : runRows.length
  return <div className="wf-sidebar wf-stack">
    <button type="button" className="primary-button" disabled={busy} onClick={() => void create()}><Plus size={15} /> 新建工作流</button>
    <nav aria-label="工作流导航">{(Object.entries(panels) as [keyof typeof panels, string][]).map(([id, label]) => <button type="button" key={id}
      aria-current={panel === id ? 'page' : undefined} onClick={() => { setPanel(id); setCategory(''); setTerm('') }}>{label}
      {id === 'active' && running.length > 0 && <small>{running.length}</small>}{id === 'review' && reviewing.length > 0 && <small className="wf-attention">{reviewing.length}</small>}</button>)}</nav>
    <label className="wf-search"><Search size={15} /><input type="search" aria-label={`搜索${panels[panel]}`} placeholder={`搜索${panels[panel]}`} value={term} onChange={event => setTerm(event.target.value)} /></label>
    {(panel === 'definitions' || panel === 'templates') && categories.length > 0 && <label className="wf-field">分类<select value={category} onChange={event => setCategory(event.target.value)}>
      <option value="">全部分类</option>{categories.map(item => <option key={item}>{item}</option>)}</select></label>}
    {panel === 'runs' && <details className="wf-stack"><summary>筛选执行历史</summary>
      <label className="wf-field">状态<select value={status} onChange={event => setStatus(event.target.value)}><option value="">全部状态</option>{runStates.map(item => <option key={item} value={item}>{statusLabel(item)}</option>)}</select></label>
      <label className="wf-field">起始日期<input type="date" value={since} onChange={event => setSince(event.target.value)} /></label>
      <label className="wf-field">结束日期<input type="date" value={until} onChange={event => setUntil(event.target.value)} /></label>
      <label className="wf-field">Agent<select value={provider} onChange={event => setProvider(event.target.value)}><option value="">全部 Agent</option>{[...providers].map(item => <option key={item} value={item}>{providerName(item)}</option>)}</select></label>
      <label className="wf-field">相关小说资源<input type="search" value={resourceTerm} onChange={event => setResourceTerm(event.target.value)} placeholder="名称或资源 ID" /></label>
    </details>}
    {error && <p role="alert" className="error-text">{error}</p>}
    {list.isPending && <p role="status" className="muted">正在读取{panels[panel]}…</p>}
    {list.isError && <p role="alert" className="error-text">{explain(list.error)} <button type="button" onClick={() => void list.refetch()}>重试</button></p>}
    {list.isSuccess && !total && <p className="muted">没有匹配的记录。</p>}
    <ul className="wf-sidebar-list" aria-label={panels[panel]}>
      {(panel === 'definitions' || panel === 'templates') && definitionRows.map(entry => {
        const legacy = hasLegacyResources(entry)
        return <li key={entry.id} className={active?.workflow === 'definition' && active.id === entry.id ? 'active' : ''}>
          <button type="button" className="wf-nav-entry" title={entry.description} disabled={panel === 'templates' && (legacy || data.templates.isFetching)}
            onClick={() => panel === 'templates' ? void create(entry, true) : open(definitionTab(entry))}>
            <Workflow size={15} /><span><strong>{entry.name}</strong><small>{legacy ? '旧版 · 需重新创建' : panel === 'templates'
              ? `从模板创建 · ${startInputRows(entry.inputs, entry.nodes.find(node => node.type === 'start')?.config.resources).length} 项输入`
              : entry.category || '未分类'}</small></span></button>
          {panel === 'definitions' && <Dropdown.Root><Dropdown.Trigger asChild><button type="button" className="icon-button" aria-label={`${entry.name}的操作`} disabled={busy}><Ellipsis size={16} /></button></Dropdown.Trigger>
            <Dropdown.Portal><Dropdown.Content className="menu-content" align="end">
              {!legacy && <><Dropdown.Item className="menu-item" onSelect={() => void change(entry)}>重命名</Dropdown.Item>
                <Dropdown.Item className="menu-item" onSelect={() => void create(entry)}><Copy size={14} /> 复制</Dropdown.Item></>}
              <Dropdown.Item className="menu-item danger" onSelect={() => void change(entry, true)}><Trash2 size={14} /> 删除</Dropdown.Item>
            </Dropdown.Content></Dropdown.Portal></Dropdown.Root>}
        </li>
      })}
      {(panel === 'active' || panel === 'review' || panel === 'runs') && runRows.map(run => <li key={run.id} className={active?.workflow === 'run' && active.id === run.id ? 'active' : ''}>
        <button type="button" className="wf-nav-entry" onClick={() => open({ workflow: 'run', id: run.id, title: run.snapshot.name })}><GitBranch size={15} /><span>
          <strong>{run.snapshot.name}</strong><small>{new Date(run.created_at).toLocaleString()}</small></span><Badge status={run.status} /></button></li>)}
      {panel === 'artifacts' && artifactRows.map(entry => <li key={entry.id} className={active?.workflow === 'artifact' && active.id === entry.id ? 'active' : ''}>
        <button type="button" className="wf-nav-entry" onClick={() => open({ workflow: 'artifact', id: entry.id, title: entry.name })}><FileText size={15} /><span><strong>{entry.name}</strong><small>{entry.type}</small></span><Badge status={entry.status} /></button></li>)}
    </ul>
    {panel === 'runs' && data.history.isFetching && <p className="muted" role="status">正在读取更早运行…</p>}
    {panel === 'runs' && data.history.isError && <p role="alert" className="error-text">{explain(data.history.error)} <button type="button" onClick={() => void data.history.refetch()}>重试</button></p>}
    {panel === 'runs' && data.moreRuns && <button type="button" onClick={data.moreRuns}>加载更早运行</button>}
    {panel === 'artifacts' && data.moreArtifacts && <button type="button" onClick={data.moreArtifacts}>加载更早产物</button>}
  </div>
}
export function WorkflowPane({ tab, project, data, resources, dark, visible, draftState, open, openResource, openSession, localDirty }: {
  tab: WorkflowTab; project: Project; data: WorkflowData; resources: Resources; dark: boolean; visible: boolean; draftState: DraftState
  open: (tab: WorkflowTab) => void; openResource: (ref: ResourceRef) => void; openSession: (id: string) => void; localDirty: (ref: ResourceRef) => boolean
}) {
  const client = useQueryClient()
  const registry = data.registry.data ?? builtinRegistry
  if (tab.workflow === 'definition') {
    const entry = data.definitions.data?.find(item => item.id === tab.id)
    if (entry && hasLegacyResources(entry)) return <section className="wf-screen wf-pad wf-stack" aria-label="不支持的旧工作流">
      <h1>{entry.name}</h1>
      <p>此工作流含有已停用的小说资源节点，不能编辑或运行。请新建工作流，在「小说输入」中通过「添加输入」选择文档。</p>
      <p className="muted">旧定义不会自动删除。如不再需要，可从「我的工作流」中手动删除。</p>
    </section>
    if (entry) return <Editor initial={entry} registry={registry} agentDefaultsLoading={data.registry.isFetching} resources={resources} dark={dark} visible={visible} draftState={draftState} started={run => {
      client.setQueryData([...workflowKey(project.id), 'run', run.id], run)
      client.setQueryData<Run[]>([...workflowKey(project.id), 'runs', 'recent'], previous => [run, ...(previous ?? []).filter(item => item.id !== run.id)].slice(0, pageSize))
      void client.invalidateQueries({ queryKey: [...workflowKey(project.id), 'runs'] })
      open({ workflow: 'run', id: run.id, title: run.snapshot.name })
    }} />
    return <div className="workspace-empty"><h1>{data.definitions.isPending ? '正在读取工作流…' : '找不到工作流定义'}</h1>
      {data.definitions.isError && <p role="alert">{explain(data.definitions.error)} <button type="button" onClick={() => void data.definitions.refetch()}>重新读取</button></p>}</div>
  }
  if (tab.workflow === 'run') return <RunView id={tab.id} project={project} resources={resources} registry={registry} dark={dark} visible={visible} draftState={draftState}
    openResource={openResource} openSession={openSession} openArtifact={(id, title) => open({ workflow: 'artifact', id, title: title ?? '创作产物' })} />
  return <ArtifactView id={tab.id} project={project} resources={resources} visible={visible} draftState={draftState} openResource={openResource}
    openRun={id => open({ workflow: 'run', id, title: '工作流运行' })} localDirty={localDirty} />
}
