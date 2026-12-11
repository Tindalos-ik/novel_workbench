import { Bot, CircleStop, ClipboardCheck, FileOutput, FolderOpen, GitFork, Play, TextCursorInput } from 'lucide-react'
import { collections } from '../../shared/api'
import type { Collection } from '../../shared/workbench'
import type { ResourceRef } from '../agent/api'
import type { Definition, Descriptor, InputType, Json, NodeType, Point, Port, StartResource, WorkflowInput, WorkflowNode } from './api'

export const nodeInfo = {
  start: ['小说输入', Play], resource: ['小说资源', FolderOpen], prompt: ['提示词', TextCursorInput], agent: ['Agent', Bot],
  condition: ['条件分支', GitFork], review: ['人工审阅', ClipboardCheck], output: ['输出产物', FileOutput], end: ['结束', CircleStop],
} as const
const port = (id: string): Port => ({ id, type: 'any' })
const types = (Object.keys(nodeInfo) as NodeType[]).filter(type => type !== 'resource')
export const builtinRegistry: Descriptor[] = types.map(type => ({
  type, name: nodeInfo[type][0], category: '', description: '', icon: '',
  fields: type === 'agent' ? [{ id: 'provider', label: 'Agent Provider', type: 'text', default: 'agy' }] : [],
  inputs: type === 'start' ? [] : [port('in')], outputs: type === 'end' ? [] : type === 'condition' ? [port('true'), port('false')] : [port('out')],
}))
export const newId = () => crypto.randomUUID().replaceAll('-', '')
export const nodeId = (type: NodeType) => `${type}_${newId().slice(0, 12)}`
export function newNode(type: Exclude<NodeType, 'resource'>, position: Point, descriptor?: Descriptor): WorkflowNode {
  const config = Object.fromEntries(descriptor?.fields.flatMap(field => field.default == null ? [] : [[field.id, field.default]]) ?? [])
  if (type === 'condition') config.conditions ??= []
  if (type === 'output') config.mode ??= 'artifact'
  return { id: nodeId(type), type, name: type === 'start' ? nodeInfo.start[0] : descriptor?.name ?? nodeInfo[type][0], description: '', config, inputs: [], outputs: [], position, strategy: {} }
}
export function newDefinition(project: string, name: string, source?: Definition, fromTemplate = false): Definition {
  const now = new Date().toISOString()
  const meta = { id: newId(), project_id: project, name, version: 1, created_at: now, updated_at: now }
  if (source) return { ...source, ...meta, nodes: fromTemplate ? source.nodes.map(node =>
    node.type === 'start' && (!node.name || node.name === '运行输入') ? { ...node, name: nodeInfo.start[0] } : node) : source.nodes }
  const start = { ...newNode('start', { x: 0, y: 0 }), id: 'start' }
  const end = newNode('end', { x: 330, y: 0 })
  return { ...meta, description: '', category: '', inputs: [], nodes: [start, end], edges: [{ id: newId(), source: start.id, target: end.id, source_port: 'out', target_port: 'in', branch: null }], outputs: {}, layout: {} }
}
export const hasLegacyResources = (definition: Definition) => definition.nodes.some(node => node.type === 'resource')
export function startResources(value: Json | undefined): StartResource[] {
  return Array.isArray(value) ? value.filter((entry): entry is StartResource =>
    !!entry && typeof entry === 'object' && !Array.isArray(entry) && typeof entry.id === 'string' && typeof entry.name === 'string') : []
}

export const documentCollections: Partial<Record<InputType, Collection>> = {
  chapter: 'chapters', volume: 'volumes', outline: 'outlines', worldbuilding: 'worldbuilding', character: 'characters',
  timeline: 'timelines', foreshadowing: 'foreshadowing', corpus: 'corpus',
}
export const isDocumentInput = (type: InputType) => type === 'resource' || Object.hasOwn(documentCollections, type)
export const bindDocumentInput = (field: WorkflowInput): StartResource => ({
  id: `resource_${newId()}`, name: field.label || field.id, selector: 'selected', reference: `{{inputs.${field.id}}}`,
})
export type StartInputRow =
  | { kind: 'field'; field: WorkflowInput; reads: StartResource[] }
  | { kind: 'document'; read: StartResource }

export function startInputRows(inputs: WorkflowInput[], config: Json | undefined): StartInputRow[] {
  const rows: StartInputRow[] = []
  const documents = new Map<string, Extract<StartInputRow, { kind: 'field' }>>()
  for (const field of inputs) {
    const row: Extract<StartInputRow, { kind: 'field' }> = { kind: 'field', field, reads: [] }
    rows.push(row)
    if (isDocumentInput(field.type)) documents.set(field.id, row)
  }
  for (const read of startResources(config)) {
    // A direct read is the same input; a derived read (e.g. previous chapters) is a different document.
    const source = (read.selector ?? 'selected') === 'selected' ? read.reference : read.selector === 'chapter' ? read.chapter : undefined
    const id = typeof source === 'string' ? /^\{\{\s*inputs\.([\w-]+)\s*\}\}$/.exec(source)?.[1] : undefined
    const row = id && documents.get(id)
    if (row) row.reads.push(read)
    else rows.push({ kind: 'document', read })
  }
  return rows
}

export function implicitDocumentAgents(definition: Definition) {
  const start = definition.nodes.find(node => node.type === 'start')
  if (!start || !startResources(start.config.resources).length) return []
  const pending = [start.id], visited = new Set(pending), agents: WorkflowNode[] = []
  const nodes = new Map(definition.nodes.map(node => [node.id, node]))
  // Only follow nodes that pass their incoming value through without an explicit expression.
  while (pending.length) {
    const id = pending.pop()
    for (const edge of definition.edges) {
      if (edge.source !== id || visited.has(edge.target)) continue
      visited.add(edge.target)
      const node = nodes.get(edge.target)
      if (node?.type === 'agent' && !Object.hasOwn(node.config, 'prompt')) agents.push(node)
      if ((node?.type === 'review' || node?.type === 'output') && !Object.hasOwn(node.config, 'content')) pending.push(node.id)
    }
  }
  return agents
}
export const isBlankInput = (value: Json | undefined) => value == null || (typeof value === 'string' && !value.trim()) || (Array.isArray(value) && !value.length)
export function upstream(definition: Definition, id: string) {
  const parents = new Set<string>()
  const pending = [id]
  while (pending.length) {
    const next = pending.pop()
    for (const edge of definition.edges) if (edge.target === next && !parents.has(edge.source)) {
      parents.add(edge.source); pending.push(edge.source)
    }
  }
  parents.delete(id)
  return parents
}
export const canCloneNode = (node: WorkflowNode) => node.type !== 'start' && node.type !== 'resource'
export function cloneNodes(definition: Definition, selected: ReadonlySet<string>) {
  const mapping = new Map(definition.nodes.filter(node => selected.has(node.id) && canCloneNode(node)).map(node => [node.id, nodeId(node.type)]))
  if (!mapping.size) return { next: definition, selection: new Set<string>() }
  const rewrite = (value: Json): Json => {
    if (typeof value === 'string') return value.replace(/(\{\{\s*nodes\.)([\w-]+)(?=\.output\b)/g, (full, prefix: string, id: string) => mapping.has(id) ? prefix + mapping.get(id) : full)
    if (Array.isArray(value)) return value.map(rewrite)
    if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, entry]) => [key, key === 'revision_node' && typeof entry === 'string' ? mapping.get(entry) ?? entry : rewrite(entry)]))
    return value
  }
  const copied = definition.nodes.filter(node => mapping.has(node.id)).map(node => ({ ...node, id: mapping.get(node.id)!, name: `${node.name} 副本`,
    config: rewrite(node.config) as WorkflowNode['config'], position: { x: node.position.x + 35, y: node.position.y + 45 } }))
  const links = definition.edges.filter(edge => mapping.has(edge.source) && mapping.has(edge.target)).map(edge => ({ ...edge, id: newId(), source: mapping.get(edge.source)!, target: mapping.get(edge.target)! }))
  return { next: { ...definition, nodes: [...definition.nodes, ...copied], edges: [...definition.edges, ...links] }, selection: new Set(mapping.values()) }
}
export const statusLabels: Record<string, string> = {
  pending: '等待执行', ready: '就绪', running: '运行中', waiting_review: '等待审阅', waiting_approval: '等待原生权限审批',
  pausing: '即将暂停', paused: '已暂停', interrupted: '已中断', failed: '失败', cancelled: '已取消', completed: '已完成', skipped: '已跳过',
  outdated: '已过期', draft: '草稿', pending_review: '待审阅', approved: '已确认', rejected: '已拒绝', applied: '已应用',
}
export const statusLabel = (status: string) => statusLabels[status] ?? status
export const isLive = (status: string) => ['pending', 'ready', 'running', 'pausing', 'waiting_approval', 'waiting_review'].includes(status)
export function text(value: unknown): string { return value == null ? '' : typeof value === 'string' ? value : JSON.stringify(value, null, 2) }
export function refList(value: unknown): ResourceRef[] {
  if (Array.isArray(value)) return value.flatMap(refList)
  if (!value || typeof value !== 'object' || !('collection' in value) || !('id' in value)) return []
  const ref = value as ResourceRef
  return collections.includes(ref.collection) && typeof ref.id === 'string' ? [ref] : []
}
export function download(name: string, extension: string, content: string) {
  const url = URL.createObjectURL(new Blob([content], { type: 'text/plain;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url; link.download = `${name.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')}.${extension}`; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
