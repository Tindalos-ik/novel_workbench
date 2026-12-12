import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, CircleStop, Clock3, FileText, Pause, Play, RotateCcw } from 'lucide-react'
import { explain } from '../../shared/api'
import { usePrompt } from '../../shared/Prompts'
import type { Project } from '../../shared/workbench'
import { agent, providerName, sessionKey } from '../agent/api'
import type { ResourceRef, Session } from '../agent/api'
import { AgentChat } from '../agent/Chat'
import type { Draft } from '../agent/Composer'
import { AgentMarkdown } from '../agent/Markdown'
import { RoleSnapshotView } from '../roles/RoleSnapshotView'
import { workflowKey, workflows } from './api'
import type { Artifact, Attempt, Control, Descriptor, Json, Review, Run, WorkflowEvent } from './api'
import type { DraftState } from './Editor'
import { refName } from './Fields'
import type { Resources } from './Fields'
import { Graph } from './Graph'
import { hasLegacyResources, isLive, refList, statusLabel, text, upstream } from './model'

const embeddedDrafts = new Map<string, Draft>()
const decisions = { approve: '确认并继续', edit: '编辑后确认', revise: '退回修改', reject: '拒绝结果', cancel: '终止工作流' } as const
type Decision = keyof typeof decisions
const tailSize = 200
export function Badge({ status }: { status: string }) { return <span className="wf-badge" data-status={status}>{statusLabel(status)}</span> }
export function Content({ value, markdown, project, open, failed }: {
  value: unknown; markdown?: boolean; project: Project; open: (ref: ResourceRef) => void; failed: (failure: unknown) => void
}) {
  return markdown && typeof value === 'string' ? <AgentMarkdown text={value} project={project.id} cwd={project.path} open={open} error={failed} /> : <pre>{value == null ? '无内容' : text(value)}</pre>
}
export function ResourceLinks({ refs, resources, open }: { refs: ResourceRef[]; resources: Resources; open: (ref: ResourceRef) => void }) {
  return refs.length ? <div className="wf-actions">{Array.from(new Map(refs.map(ref => [`${ref.collection}:${ref.id}`, ref]))).map(([key, ref]) => <button type="button" className="agent-link" key={key} onClick={() => open(ref)}><FileText size={14} /> {refName(resources, ref)}</button>)}</div> : null
}
function duration(start?: string | null, finish?: string | null, clock = Date.now()) {
  if (!start) return ''
  const seconds = Math.floor(Math.max(0, (finish ? Date.parse(finish) : clock) - Date.parse(start)) / 1000)
  return Number.isFinite(seconds) ? seconds >= 60 ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒` : `${seconds} 秒` : ''
}
function LogEvent({ event }: { event: WorkflowEvent }) {
  return <li><details><summary>{event.kind === 'agent.event' ? text(event.data.kind) : event.kind} · {new Date(event.time).toLocaleTimeString()}</summary><pre>{text(event.data)}</pre></details></li>
}

function LinkedAgent({ project, id, openResource, openSession }: { project: Project; id: string; openResource: (ref: ResourceRef) => void; openSession: (id: string) => void }) {
  const client = useQueryClient()
  const session = useQuery({ queryKey: sessionKey(project.id, id), queryFn: ({ signal }) => agent.session(project.id, id, signal) })
  if (!session.data) return session.isError ? <p role="alert" className="error-text">{explain(session.error)} <button type="button" onClick={() => void session.refetch()}>重新读取会话</button></p> : <p role="status">正在读取 Agent 会话…</p>
  return <div className="wf-embedded-agent"><AgentChat inspect session={session.data} draftCache={embeddedDrafts}
    onSession={value => client.setQueryData(sessionKey(project.id, id), value)} openSession={(entry: Session) => openSession(entry.id)} openDocument={(collection, entry) => openResource({ collection, id: entry })} /></div>
}
function ReviewPane({ run, node, attempt, review, project, resources, session, busy, visible, draftState, submit, openResource, openSession, failed }: {
  run: Run; node: string; attempt?: Attempt; review: Review; project: Project; resources: Resources; session?: string; busy: boolean; visible: boolean
  draftState: DraftState; submit: (command: Control) => void; openResource: (ref: ResourceRef) => void; openSession: (id: string) => void; failed: (failure: unknown) => void
}) {
  const ask = usePrompt()
  const original = text(review.content)
  const [draft, setDraft] = useState(original)
  const [feedback, setFeedback] = useState('')
  const [edit, setEdit] = useState(false)
  const [compare, setCompare] = useState(review.reference != null)
  const referenceSections = review.reference && typeof review.reference === 'object' && !Array.isArray(review.reference) && !refList(review.reference).length
    ? Object.entries(review.reference) : undefined
  const [error, setError] = useState('')
  const json = typeof review.content !== 'string' && review.content !== undefined && review.content !== null
  const key = `run:${run.id}`
  const dirty = draft !== original || !!feedback.trim()
  useEffect(() => { draftState(key, busy ? 'saving' : dirty ? 'dirty' : undefined) }, [busy, dirty, draftState, key])
  useEffect(() => () => draftState(key), [draftState, key])
  const allowed = review.actions ?? Object.keys(decisions)
  const revisionTarget = run.snapshot.nodes.find(item => item.id === review.revision_node)
  const canRevise = !!review.revision_node && (review.revision_count ?? 0) < (review.max_revisions ?? 3)
  async function decide(decision: Decision) {
    setError('')
    let content: Json = draft
    if (decision === 'edit' && json) {
      try { content = JSON.parse(draft) as Json } catch { setError('草稿不是有效的 JSON。'); return }
    }
    if (decision === 'revise' && (!canRevise || !feedback.trim())) { setError('退回修改必须填写作者意见。'); return }
    if ((decision === 'reject' || decision === 'cancel') && !await ask({ title: `${decisions[decision]}？`, description: '当前运行不会继续调度后续节点。', action: decisions[decision], danger: true })) return
    const attemptId = review.attempt_id ?? attempt?.id
    submit({ action: 'review', payload: { node_id: node, ...(attemptId && { attempt_id: attemptId }), decision,
      ...(feedback.trim() && { feedback: feedback.trim() }), ...(decision === 'edit' && { content }) } })
  }
  return <section className="wf-review wf-stack" aria-label="作者审阅">
    <header className="wf-heading"><div><small>作者审阅</small><h2>{run.snapshot.nodes.find(item => item.id === node)?.name ?? '人工审阅'}</h2></div>
      <div className="wf-actions"><button type="button" aria-pressed={compare} onClick={() => setCompare(!compare)}>原文与草稿对照</button>
        {allowed.includes('edit') && <button type="button" aria-pressed={edit} onClick={() => setEdit(!edit)}>{edit ? '预览草稿' : '编辑草稿'}</button>}
        {session && <button type="button" onClick={() => openSession(session)}><Bot size={14} /> 关联 Agent 会话</button>}</div></header>
    <ResourceLinks refs={[...refList(review.resources), ...refList(review.reference), ...Object.values(run.inputs).flatMap(refList)]} resources={resources} open={openResource} />
    <div className={`wf-review-columns${compare ? ' wf-compare' : ''}`}>
      {compare && <article className="wf-reading"><h3>{review.reference == null ? '原始待审阅内容' : '对照原文'}</h3>
        {referenceSections?.length ? referenceSections.map(([title, content]) => <section key={title} className="wf-review-section"><h4>{title}</h4>
          <Content value={content} markdown project={project} open={openResource} failed={failed} /></section>)
          : <Content value={review.reference ?? review.content} markdown project={project} open={openResource} failed={failed} />}</article>}
      <article className="wf-reading"><h3>工作流草稿</h3>{edit ? <textarea aria-label="审阅草稿" value={draft} disabled={busy} onChange={event => setDraft(event.target.value)} />
        : <Content value={draft} markdown={!json} project={project} open={openResource} failed={failed} />}</article>
    </div>
    <details><summary>工作流输入与节点原始输入</summary><pre>{text({ workflow: run.inputs, node: attempt?.inputs })}</pre></details>
    <label className="wf-field">作者意见<textarea rows={3} disabled={busy} value={feedback} onChange={event => setFeedback(event.target.value)} /></label>
    {revisionTarget && <p className="muted">退回将重跑「{revisionTarget.name}」 · 已退回 {review.revision_count ?? 0} / {review.max_revisions ?? 3} 次</p>}
    {error && <p className="error-text" role="alert">{error}</p>}
    <div className="wf-actions">{(Object.entries(decisions) as [Decision, string][]).filter(([decision]) => decision === 'cancel' || allowed.includes(decision)).map(([decision, label]) =>
      <button key={decision} type="button" className={decision === 'approve' || decision === 'edit' ? 'primary-button' : undefined}
        disabled={busy || !visible || (decision === 'edit' && draft === original) || (decision === 'approve' && draft !== original) || (decision === 'revise' && !canRevise)} onClick={() => void decide(decision)}>{label}</button>)}</div>
  </section>
}
export function RunView({ id, project, resources, registry, dark, visible, draftState, openResource, openSession, openArtifact }: {
  id: string; project: Project; resources: Resources; registry: Descriptor[]; dark: boolean; visible: boolean; draftState: DraftState
  openResource: (ref: ResourceRef) => void; openSession: (id: string) => void; openArtifact: (id: string, title?: string) => void
}) {
  const key = workflowKey(project.id)
  const client = useQueryClient()
  const ask = usePrompt()
  const [inspectNode, setInspectNode] = useState<string>()
  const [attemptId, setAttemptId] = useState<string>()
  const [revisionFocus, setRevisionFocus] = useState<{ id: string }>()
  const [show, setShow] = useState<'review' | 'graph'>('review')
  const [showAgent, setShowAgent] = useState(false)
  const [error, setError] = useState('')
  const [clock, setClock] = useState(Date.now)
  const query = useQuery({ queryKey: [...key, 'run', id], queryFn: ({ signal }) => workflows.run(project.id, id, signal), enabled: visible,
    refetchInterval: query => visible && query.state.data && !hasLegacyResources(query.state.data.snapshot) &&
      (isLive(query.state.data.status) || query.state.data.status === 'paused') ? 1200 : false })
  const run = query.data
  const readOnly = !!run && hasLegacyResources(run.snapshot)
  const running = !!run && !readOnly && isLive(run.status)
  useEffect(() => {
    if (!running || !visible) return
    const timer = setInterval(() => setClock(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [running, visible])
  const eventKey = [...key, 'events', id]
  const events = useQuery({ queryKey: eventKey, enabled: visible && !!run, refetchInterval: visible && running ? 1000 : false, queryFn: async ({ signal }) => {
    const previous = client.getQueryData<WorkflowEvent[]>(eventKey) ?? []
    const batch: WorkflowEvent[] = []
    let cursor = previous.at(-1)?.seq ?? 0
    for (;;) {
      const page = await workflows.events(project.id, id, cursor, tailSize, signal)
      if (!page.length) break
      batch.push(...page)
      const next = page.at(-1)?.seq ?? 0
      if (page.length < tailSize || next <= cursor) break
      cursor = next
    }
    return batch.length ? [...previous, ...batch] : previous
  } })
  useEffect(() => { if (run?.finished_at && visible) void events.refetch() }, [run?.finished_at, visible, events.refetch])
  const artifacts = useQuery({ queryKey: [...key, 'run-artifacts', id], queryFn: ({ signal }) => workflows.artifacts(project.id, { execution_id: id, limit: 500 }, signal),
    enabled: visible && !!run?.artifacts.length, refetchInterval: visible && running ? 2500 : false })
  const control = useMutation({ mutationFn: (command: Control) => workflows.control(project.id, id, command), onMutate: ({ action, payload }) => {
    setError('')
    if (action === 'review' && payload.decision === 'revise' && typeof payload.node_id === 'string') {
      return run?.nodes[payload.node_id]?.review?.revision_node ?? undefined
    }
  }, onSuccess: (next, command, revisionTarget) => {
    client.setQueryData([...key, 'run', id], next)
    void client.invalidateQueries({ queryKey: [...key, 'runs'] })
    void client.invalidateQueries({ queryKey: [...key, 'events', id] })
    void client.invalidateQueries({ queryKey: [...key, 'artifacts'] })
    void client.invalidateQueries({ queryKey: [...key, 'run-artifacts', id] })
    if (command.action === 'review') setRevisionFocus(revisionTarget ? { id: revisionTarget } : undefined)
    if (revisionTarget) {
      setInspectNode(undefined)
      setAttemptId(undefined)
      setShowAgent(false)
    }
    if (revisionTarget || next.status !== 'waiting_review') setShow('review')
  }, onError: failure => { setError(explain(failure)); void query.refetch() } })
  const fail = (failure: unknown) => setError(explain(failure))
  if (!run) return query.isError ? <p className="workspace-error" role="alert">{explain(query.error)} <button type="button" onClick={() => void query.refetch()}>重试</button></p> : <p className="wf-pad" role="status">正在读取运行快照…</p>
  const reviewing = readOnly ? undefined : Object.entries(run.nodes).find(([, node]) => node.status === 'waiting_review')
  const active = Object.entries(run.nodes).find(([, node]) => ['running', 'waiting_review', 'waiting_approval', 'ready', 'failed', 'interrupted'].includes(node.status))
  const lastCompleted = Object.entries(run.nodes).filter(([, state]) => state.status === 'completed').at(-1)?.[0]
  const returning = revisionFocus && !reviewing && ['pending', 'ready', 'running', 'waiting_approval', 'failed', 'interrupted']
    .includes(run.nodes[revisionFocus.id]?.status) ? revisionFocus : undefined
  const currentNode = returning?.id ?? active?.[0]
  const node = run.snapshot.nodes.find(item => item.id === (inspectNode ?? currentNode ?? lastCompleted))
  const state = node && run.nodes[node.id]
  const attempt = state?.attempts.find(item => item.id === attemptId) ?? state?.attempts.at(-1)
  const nodeEvents = events.data?.filter(event => event.data?.node_id === node?.id && (!attempt?.id || !event.data?.attempt_id || event.data.attempt_id === attempt.id)) ?? []
  const metadata = attempt?.metadata
  const role = attempt?.roleSnapshot ?? (node && run.roleSnapshots?.[node.id])
  const delivery = nodeEvents.find(event => event.kind === 'agent.event' && event.data.kind === 'role.context')?.data.data
  const transmitted = delivery && typeof delivery === 'object' && 'transmittedSkills' in delivery && Array.isArray(delivery.transmittedSkills)
    ? delivery.transmittedSkills.filter((id): id is string => typeof id === 'string') : undefined
  const latestAgent = nodeEvents.filter(event => event.kind === 'agent.event' && typeof event.data.session_id === 'string').at(-1)
  const session = attempt?.session_id ?? (typeof metadata?.session_id === 'string' ? metadata.session_id : undefined) ?? (typeof latestAgent?.data?.session_id === 'string' ? latestAgent.data.session_id : undefined)
  const reviewConfig = reviewing?.[1].review
  const reviewParents = reviewing && upstream(run.snapshot, reviewing[0])
  const upstreamSession = reviewConfig?.revision_node && run.nodes[reviewConfig.revision_node]?.attempts.at(-1)?.session_id
    || run.snapshot.nodes.filter(item => item.type === 'agent' && reviewParents?.has(item.id)).map(item => run.nodes[item.id]?.attempts.at(-1)?.session_id).filter(Boolean).at(-1)
  const entries = new Map<string, Artifact>(artifacts.data?.map(item => [item.id, item]))
  const retryNode = ['failed', 'interrupted'].includes(run.status) ? Object.entries(run.nodes).find(([, item]) => item.status === run.status) : undefined
  const counts = Object.values(run.nodes).reduce<Record<string, number>>((map, item) => { map[item.status] = (map[item.status] ?? 0) + 1; return map }, {})
  return <section className="wf-screen" aria-label="工作流运行">
    <header className="wf-heading"><div><small>运行快照 · {new Date(run.created_at).toLocaleString()}</small><h1>{run.snapshot.name}</h1></div>
      <div className="wf-actions"><Badge status={run.status} /><span title="执行耗时"><Clock3 size={14} /> {duration(run.created_at, run.finished_at ?? (running ? undefined : run.updated_at), clock)}</span>
        {readOnly ? <span className="muted">旧版历史 · 只读</span> : <>
        {run.pause_requested && <span className="muted">当前节点结束后暂停</span>}
        {['pending', 'running', 'waiting_approval'].includes(run.status) && !run.pause_requested && <button type="button" disabled={control.isPending} onClick={() => control.mutate({ action: 'pause', payload: {} })}><Pause size={14} /> 暂停</button>}
        {(run.status === 'paused' || run.pause_requested) && <button type="button" disabled={control.isPending} onClick={() => control.mutate({ action: 'resume', payload: {} })}><Play size={14} /> {run.pause_requested ? '取消暂停请求' : '继续'}</button>}
        {!['failed', 'interrupted', 'cancelled', 'completed', 'waiting_review'].includes(run.status) && <button type="button" disabled={control.isPending} onClick={() => void ask({ title: '取消本次运行？', description: '将停止正在进行的节点并取消后续调度。', action: '取消运行', danger: true }).then(ok => { if (ok) control.mutate({ action: 'cancel', payload: {} }) })}><CircleStop size={14} /> 取消</button>}
        {retryNode && <button type="button" disabled={control.isPending} onClick={() => {
          const [nodeId, failedNode] = retryNode, last = failedNode.attempts.at(-1)
          const danger = run.snapshot.nodes.find(item => item.id === nodeId)?.type === 'agent' && (run.status === 'interrupted' || !!last?.task_id)
          const retry = () => control.mutate({ action: 'retry', payload: { node_id: nodeId, ...(last?.id && { attempt_id: last.id }), ...(danger && { confirm_side_effects: true }) } })
          if (danger) void ask({ title: '确认重试 Agent 节点？', description: '上一轮可能已修改文件。请先检查项目；重试会重新运行该节点。', action: '确认重试', danger: true }).then(ok => { if (ok) retry() })
          else retry()
        }}><RotateCcw size={14} /> 重试节点</button>}
        </>}
      </div></header>
    <div className="wf-toolbar wf-actions"><span>当前：{run.snapshot.nodes.find(item => item.id === currentNode)?.name ?? '—'}</span>
      {Object.entries(counts).map(([status, count]) => <small key={status} className="muted">{statusLabel(status)} {count}</small>)}
      {reviewConfig && <><button type="button" aria-pressed={show === 'review'} onClick={() => setShow('review')}>作者审阅</button><button type="button" aria-pressed={show === 'graph'} onClick={() => setShow('graph')}>运行画布</button></>}
    </div>
    {(error || run.error || query.isError) && <p className="workspace-error" role="alert">{error || text(run.error) || explain(query.error)}</p>}
    {reviewing && reviewConfig && <div className="wf-scroll" hidden={show !== 'review'}><ReviewPane key={`${reviewing[0]}:${reviewConfig.attempt_id}`} run={run} node={reviewing[0]} attempt={reviewing[1].attempts.at(-1)}
      review={reviewConfig} project={project} resources={resources} visible={visible && show === 'review'} session={upstreamSession} busy={control.isPending} draftState={draftState}
      submit={command => control.mutate(command)} openResource={openResource} openSession={openSession} failed={fail} /></div>}
    {visible && (!reviewConfig || show === 'graph') && <div className="wf-graph-layout">
      <Graph definition={run.snapshot} registry={registry} dark={dark} run={run}
        focus={returning} selectedNode={node?.id}
        inspect={id => { setRevisionFocus(undefined); setInspectNode(id); setAttemptId(undefined); setShowAgent(false) }} />
      <aside className="wf-inspector wf-stack" aria-label="运行详情">
        {node && state && <><h2>{node.name}</h2><Badge status={state.status} />
          {state.status === 'waiting_approval' && <p className="muted">文件或命令权限：在 Agent 会话中审批</p>}
          {!!state.attempts.length && <label className="wf-field">历史执行尝试<select value={attempt?.id ?? ''} onChange={event => { setAttemptId(event.target.value); setShowAgent(false) }}>
            {state.attempts.map((item, index) => <option key={item.id ?? index} value={item.id}>第 {index + 1} 次 · {statusLabel(item.status ?? '')}</option>)}</select></label>}
          {attempt && <small className="muted">{duration(attempt.started_at, attempt.finished_at, clock)}{metadata?.provider ? ` · ${providerName(text(metadata.provider))}` : ''}{metadata?.model ? ` · ${text(metadata.model)}` : ''}</small>}
          {role && <details><summary>{attempt?.roleSnapshot ? '节点角色快照' : '启动角色快照'} · {role.role.name}</summary>
            <RoleSnapshotView snapshot={role} />
            {transmitted && transmitted.length > 0 && <p className="muted">本轮已传递的 Skills：{transmitted.join('、')}</p>}
            <ResourceLinks refs={role.resources} resources={resources} open={openResource} />
          </details>}
          {session && <div className="wf-actions"><button type="button" aria-expanded={showAgent} onClick={() => setShowAgent(!showAgent)}><Bot size={14} /> {state.status === 'waiting_approval' ? '查看原生权限请求' : '实时 Agent 轨迹'}</button>
            <button type="button" onClick={() => openSession(session)}>打开完整会话</button></div>}
          {showAgent && session && <LinkedAgent key={session} id={session} project={project} openResource={openResource} openSession={openSession} />}
          <details open><summary>节点输出</summary><Content value={attempt ? attempt.output : state.output} markdown={node.type !== 'agent' || (role ? role.format : node.config.format) !== 'text'} project={project} open={openResource} failed={fail} /></details>
          {metadata?.usage != null && <details><summary>Token 使用与 Agent 元数据</summary><pre>{text(metadata)}</pre></details>}
          {metadata && metadata.usage == null && <details><summary>执行元数据</summary><pre>{text(metadata)}</pre></details>}
          {attempt?.error != null && <p className="error-text">{text(attempt.error)}</p>}
          {attempt?.reviewer_feedback && <p>作者意见：{attempt.reviewer_feedback}</p>}
          {attempt?.feedback && <p>上次退回意见：{attempt.feedback}</p>}
          <details><summary>节点输入</summary><pre>{text(attempt?.inputs) || '无输入'}</pre></details>
        </>}
        <details><summary>节点执行日志（{nodeEvents.length}）</summary>
          <ol className="wf-events">{nodeEvents.map(event => <LogEvent key={event.seq} event={event} />)}</ol>
        </details>
        <details><summary>全部运行事件（{events.data?.length ?? 0}）</summary>
          {events.isError && <p role="alert" className="error-text">{explain(events.error)} <button type="button" onClick={() => void events.refetch()}>重试</button></p>}
          <ol className="wf-events">{events.data?.map(event => <LogEvent key={event.seq} event={event} />)}</ol>
        </details>
        <details><summary>本次运行输入</summary><pre>{text(run.inputs)}</pre><ResourceLinks refs={Object.values(run.inputs).flatMap(refList)} resources={resources} open={openResource} /></details>
        {run.result != null && <details open><summary>运行结果</summary><Content value={run.result.output} markdown project={project} open={openResource} failed={fail} />
          <ResourceLinks refs={refList(run.result.resources)} resources={resources} open={openResource} />
          {run.result.statistics && <details><summary>节点与 Agent 使用统计</summary><pre>{text(run.result.statistics)}</pre></details>}</details>}
        <section className="wf-stack"><h3>创作产物（{run.artifacts.length}）</h3>
          {run.artifacts.map(value => {
            const id = typeof value === 'string' ? value : value.id, entry = entries.get(id) ?? (typeof value === 'string' ? undefined : value)
            return <div className="wf-actions" key={id}><button type="button" className="agent-link" onClick={() => openArtifact(id, entry?.name)}><FileText size={14} /> {entry?.name ?? id}</button>{entry && <Badge status={entry.status} />}</div>
          })}</section>
      </aside>
    </div>}
  </section>
}
