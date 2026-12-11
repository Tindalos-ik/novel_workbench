import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, Copy, Play, Plus, Redo2, Save, Trash2, Undo2 } from 'lucide-react'
import { explain } from '../../shared/api'
import { Modal } from '../../shared/Prompts'
import { InputValue } from './Fields'
import type { Resources } from './Fields'
import { Graph, connectionEdge } from './Graph'
import { NamedFields, NodeConfig } from './NodeConfig'
import { canCloneNode, cloneNodes, implicitDocumentAgents, isBlankInput, newId, newNode, nodeInfo, startResources } from './model'
import { workflowKey, workflows } from './api'
import type { Definition, Descriptor, JsonMap, Run, StartResource, Validation, WorkflowInput, WorkflowNode } from './api'

export type DraftStatus = 'dirty' | 'saving'
export type DraftState = (key: string, state?: DraftStatus) => void
const historySize = 100
function withDocumentReads(node: WorkflowNode, reads: StartResource[]): WorkflowNode {
  const config = { ...node.config }
  if (reads.length) config.resources = reads
  else delete config.resources
  return { ...node, config }
}
function Launch({ definition, resources, close, started }: { definition: Definition; resources: Resources; close: () => void; started: (run: Run) => void }) {
  const [values, setValues] = useState<JsonMap>({})
  const valueOf = (input: WorkflowInput) => Object.hasOwn(values, input.id) ? values[input.id] : input.default
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  async function launch() {
    if (pending) return
    const missing = definition.inputs.find(input => input.required && isBlankInput(valueOf(input)))
    if (missing) { setError(`请填写「${missing.label || missing.id}」。`); return }
    setPending(true); setError('')
    try { started(await workflows.start(definition.project_id, definition.id, values)) }
    catch (failure) { setError(explain(failure)); setPending(false) }
  }
  return <Modal title={`运行「${definition.name}」`} description="本次运行使用已保存的工作流快照。" close={close} busy={pending}>
    <form className="dialog-form" onSubmit={event => { event.preventDefault(); void launch() }}><fieldset disabled={pending} className="wf-stack wf-launch-fields">
      {definition.inputs.map(input => <InputValue key={input.id} field={input} label={`${input.label || input.id}${input.required ? ' *' : ''}`}
        project={definition.project_id} resources={resources} value={valueOf(input)} change={value => setValues(previous => ({ ...previous, [input.id]: value }))} />)}
      {!definition.inputs.length && <p className="muted">此工作流不需要额外输入。</p>}
    </fieldset>{error && <p role="alert" className="error-text">{error}</p>}
    <div className="dialog-actions"><button type="button" onClick={close} disabled={pending}>取消</button><button type="submit" className="primary-button" disabled={pending}><Play size={14} /> {pending ? '正在启动…' : '开始运行'}</button></div></form>
  </Modal>
}
export function Editor({ initial, registry, agentDefaultsLoading, resources, dark, visible, draftState, started }: {
  initial: Definition; registry: Descriptor[]; agentDefaultsLoading: boolean; resources: Resources; dark: boolean; visible: boolean; draftState: DraftState; started: (run: Run) => void
}) {
  const client = useQueryClient()
  const [history, setHistory] = useState(() => ({ past: [] as Definition[], present: initial, future: [] as Definition[] }))
  const [saved, setSaved] = useState(initial)
  const [selection, setSelection] = useState(() => ({ nodes: new Set<string>(), edges: new Set<string>() }))
  const selectionRef = useRef(selection)
  const [adding, setAdding] = useState(false)
  const [focus, setFocus] = useState<{ id: string }>()
  const [validation, setValidation] = useState<Validation>()
  const [error, setError] = useState('')
  const [pending, setPending] = useState<'save' | 'validate' | 'run'>()
  const [launch, setLaunch] = useState<Definition>()
  const definition = history.present
  const dirty = definition !== saved
  const selected = selection.nodes.size === 1 ? definition.nodes.find(node => selection.nodes.has(node.id)) : undefined
  const startNode = definition.nodes.find(node => node.type === 'start')
  const canCopy = definition.nodes.some(node => selection.nodes.has(node.id) && canCloneNode(node))
  const canRemove = selection.edges.size > 0 || definition.nodes.some(node => node.type !== 'start' && selection.nodes.has(node.id))
  const invalid = validation ? new Set([...validation.errors, ...(validation.warnings ?? [])].flatMap(issue => issue.node_id ? [issue.node_id] : [])) : undefined
  useEffect(() => { draftState(`definition:${definition.id}`, pending ? 'saving' : dirty ? 'dirty' : undefined) }, [definition.id, dirty, draftState, pending])
  useEffect(() => () => draftState(`definition:${definition.id}`), [definition.id, draftState])
  useEffect(() => {
    if (dirty || pending || initial === saved || initial.updated_at === saved.updated_at) return
    setSaved(initial)
    setHistory({ past: [], present: initial, future: [] })
    setValidation(undefined)
  }, [dirty, initial, pending, saved])
  function select(nodes: Set<string> | undefined, edges: Set<string> | undefined) {
    const value = { nodes: nodes ?? selectionRef.current.nodes, edges: edges ?? selectionRef.current.edges }
    selectionRef.current = value; setSelection(value)
  }
  function commit(update: (previous: Definition) => Definition) {
    setHistory(previous => {
      const next = update(previous.present)
      return next === previous.present ? previous : { past: [...previous.past.slice(-(historySize - 1)), previous.present], present: next, future: [] }
    })
    setValidation(undefined)
  }
  function step(redo: boolean) {
    setHistory(previous => {
      const from = redo ? previous.future : previous.past, next = from.at(-1)
      if (!next) return previous
      return redo ? { past: [...previous.past, previous.present], present: next, future: from.slice(0, -1) }
        : { past: from.slice(0, -1), present: next, future: [...previous.future, previous.present] }
    })
    select(new Set(), new Set()); setValidation(undefined)
  }
  function remove(nodes: string[], edges: string[]) {
    const nodeIds = new Set(nodes.filter(id => id !== startNode?.id)), edgeIds = new Set(edges)
    if (!nodeIds.size && !edgeIds.size) return
    commit(current => ({ ...current, nodes: current.nodes.filter(node => !nodeIds.has(node.id)), edges: current.edges.filter(edge => !edgeIds.has(edge.id) && !nodeIds.has(edge.source) && !nodeIds.has(edge.target)) }))
    select(new Set(), new Set())
  }
  function add(descriptor: Descriptor) {
    const { type } = descriptor
    if (type === 'resource' || (type === 'start' && startNode)) return
    const near = selected ?? definition.nodes.at(-1)
    const node = newNode(type, near ? { x: near.position.x + 50, y: near.position.y + 110 } : { x: 0, y: 0 }, descriptor)
    commit(current => ({ ...current, nodes: [...current.nodes, node] })); select(new Set([node.id]), new Set()); setAdding(false); setFocus({ id: node.id })
  }
  async function execute(action: 'save' | 'validate' | 'run') {
    if (pending || launch) return
    setError(''); setPending(action)
    try {
      const submitted = { ...definition, version: saved.version, updated_at: saved.updated_at }
      if (action !== 'save') {
        const result = await workflows.validate(submitted.project_id, submitted)
        const implicit = implicitDocumentAgents(submitted)
        const validation = implicit.length ? { ...result, valid: false, errors: [...result.errors, ...implicit.map(node => ({
          node_id: node.id, message: `请为「${node.name || 'Agent'}」明确填写任务提示词，避免把小说文档随上游的完整输出发给 Agent。`,
        }))] } : result
        setValidation(validation)
        if (action === 'validate' || !validation.valid) return
      }
      const next = dirty ? await workflows.update(submitted.project_id, submitted) : saved
      if (dirty) {
        client.setQueryData<Definition[]>([...workflowKey(next.project_id), 'definitions'], previous => previous?.map(entry => entry.id === next.id ? next : entry))
        setSaved(next)
        setHistory(previous => ({ ...previous, present: next }))
      }
      if (action === 'run') setLaunch(next)
    } catch (failure) { setError(explain(failure)) }
    finally { setPending(undefined) }
  }
  const shortcuts = useRef({ dirty, pending, launch, execute, step })
  shortcuts.current = { dirty, pending, launch, execute, step }
  useEffect(() => {
    if (!visible) return
    const key = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || shortcuts.current.launch) return
      const name = event.key.toLowerCase()
      if (name === 's') { event.preventDefault(); if (shortcuts.current.dirty) void shortcuts.current.execute('save'); return }
      if (shortcuts.current.pending || (event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable], [role="dialog"]'))) return
      if (name === 'z' || name === 'y') { event.preventDefault(); shortcuts.current.step(name === 'y' || event.shiftKey) }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [visible])
  return <section className="wf-screen" aria-label="工作流编辑器">
    <header className="wf-heading"><div><small>工作流定义 · {definition.category || '未分类'}</small><h1>{definition.name || '未命名工作流'}</h1></div>
      <div className="wf-actions"><span className="muted">{pending === 'save' ? '正在保存…' : dirty ? '未保存' : '已保存'}</span>
        <button type="button" disabled={!!pending || !dirty} onClick={() => void execute('save')}><Save size={15} /> 保存</button>
        <button type="button" disabled={!!pending} onClick={() => void execute('validate')}><CheckCircle2 size={15} /> 验证</button>
        <button type="button" className="primary-button" disabled={!!pending} onClick={() => void execute('run')}><Play size={15} /> 运行</button></div></header>
    {error && <p className="workspace-error" role="alert">{error}</p>}
    <div className="wf-toolbar wf-actions">
      <div className="wf-add"><button type="button" disabled={!!pending} aria-expanded={adding} onClick={() => setAdding(!adding)}><Plus size={15} /> 添加节点</button>
        {adding && <div className="wf-node-menu" aria-label="节点类型">{registry.map(item => {
          if (item.type === 'resource' || (item.type === 'start' && startNode)) return null
          const Icon = nodeInfo[item.type][1]
          const loading = item.type === 'agent' && agentDefaultsLoading
          return <button type="button" key={item.type} disabled={loading} title={loading ? '正在读取项目 Agent 默认值' : item.description}
            onClick={() => add(item)}><Icon size={15} /> {nodeInfo[item.type][0]}</button>
        })}</div>}</div>
      <button type="button" disabled={!!pending || !history.past.length} onClick={() => step(false)}><Undo2 size={15} /> 撤销</button>
      <button type="button" disabled={!!pending || !history.future.length} onClick={() => step(true)}><Redo2 size={15} /> 重做</button>
      <button type="button" disabled={!!pending || !canCopy} onClick={() => {
        const clone = cloneNodes(definition, selection.nodes); commit(() => clone.next); select(clone.selection, new Set())
      }}><Copy size={14} /> 复制节点</button>
      <button type="button" disabled={!!pending || !canRemove} onClick={() => remove([...selection.nodes], [...selection.edges])}><Trash2 size={14} /> 删除选中</button>
      <small className="muted">拖框多选 · 空格拖动画布</small>
    </div>
    {validation && <div className="wf-validation" role="status"><strong>{validation.valid ? '验证通过' : '验证未通过'}</strong>
      {[...validation.errors, ...(validation.warnings ?? [])].map((issue, i) => {
        const id = issue.node_id ?? definition.edges.find(edge => edge.id === issue.edge_id)?.source
        return <div key={i}>{id ? <button type="button" className="agent-link" onClick={() => { select(new Set([id]), new Set()); setFocus({ id }) }}>{issue.message}</button> : issue.message}</div>
      })}</div>}
    <div className="wf-graph-layout">
      {visible && <Graph definition={definition} registry={registry} dark={dark} focus={focus} invalid={invalid} actions={pending ? undefined : {
        selection: selection.nodes, edgeSelection: selection.edges, select,
        connect: connection => commit(current => ({ ...current, edges: [...current.edges, connectionEdge(connection, newId())] })), delete: remove,
        move: positions => commit(current => ({ ...current, nodes: current.nodes.map(node => positions.has(node.id) ? { ...node, position: positions.get(node.id)! } : node) })),
        viewport: viewport => commit(current => ({ ...current, layout: { ...current.layout, viewport: { ...viewport } } })),
      }} />}
      <aside className="wf-inspector" aria-label="工作流配置"><fieldset className="wf-stack" disabled={!!pending}>
        {selected ? <NodeConfig key={selected.id} definition={definition} node={selected} resources={resources} descriptor={registry.find(item => item.type === selected.type)}
          change={(patch, read) => commit(current => ({ ...current, nodes: current.nodes.map(node => node.id === selected.id ? { ...node, ...patch }
            : node.type === 'start' && read ? withDocumentReads(node, [...startResources(node.config.resources), read]) : node) }))}
          changeInputs={(inputs, reads) => commit(current => ({ ...current, inputs,
            nodes: current.nodes.map(node => node.id === selected.id ? withDocumentReads(node, reads) : node) }))} /> : <>
          <h2>{selection.nodes.size > 1 ? `已选 ${selection.nodes.size} 个节点` : '工作流配置'}</h2>
          <label className="wf-field">名称<input value={definition.name} onChange={event => commit(current => ({ ...current, name: event.target.value }))} /></label>
          <label className="wf-field">分类<input value={definition.category} onChange={event => commit(current => ({ ...current, category: event.target.value }))} /></label>
          <label className="wf-field">说明<textarea rows={3} value={definition.description} onChange={event => commit(current => ({ ...current, description: event.target.value }))} /></label>
          <details><summary>工作流输出</summary><NamedFields label="添加命名输出" definition={definition} value={definition.outputs} change={outputs => commit(current => ({ ...current, outputs }))} /></details>
        </>}
      </fieldset></aside>
    </div>
    {visible && launch && <Launch definition={launch} resources={resources} close={() => setLaunch(undefined)} started={run => { setLaunch(undefined); started(run) }} />}
  </section>
}
