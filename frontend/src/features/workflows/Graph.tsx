import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Background, Controls, Handle, Position, ReactFlow, SelectionMode, useUpdateNodeInternals } from '@xyflow/react'
import type { Connection, Edge, Node, NodeProps, OnNodesChange, ReactFlowInstance, Viewport } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import type { Definition, Descriptor, Point, Port, Run, WorkflowEdge } from './api'
import { builtinRegistry, nodeInfo, startInputRows, statusLabel, upstream } from './model'

interface CardData extends Record<string, unknown> {
  title: string; kind: keyof typeof nodeInfo; inputs: Port[]; outputs: Port[]; status?: string; invalid?: boolean; summary?: string
}
type Card = Node<CardData, 'workflow'>
const noPorts: Port[] = []
const builtin = new Map(builtinRegistry.map(item => [item.type, item]))
const legacyResourcePorts = {
  inputs: [{ id: 'in', type: 'any' }],
  outputs: [{ id: 'out', type: 'object' }, { id: 'content', type: 'string' }, { id: 'resources', type: 'array' }],
} satisfies Pick<Descriptor, 'inputs' | 'outputs'>
const portCaption = (id: string) => id === 'true' ? '真' : id === 'false' ? '假' : id
function WorkflowCard({ id, data }: NodeProps<Card>) {
  const [label, Icon] = nodeInfo[data.kind]
  const update = useUpdateNodeInternals()
  const handles = `${data.inputs.map(port => port.id).join(',')}|${data.outputs.map(port => port.id).join(',')}`
  useEffect(() => { update(id) }, [handles, id, update])
  return <div data-kind={data.kind} data-status={data.status} className={`wf-node${data.invalid ? ' wf-invalid' : ''}`}>
    {data.inputs.map((port, i) => <Handle key={port.id} id={port.id} type="target" position={Position.Left} style={{ top: `${100 * (i + 1) / (data.inputs.length + 1)}%` }} />)}
    <div className="wf-node-type"><Icon size={15} /><span>{label}</span></div>
    {(data.kind !== 'start' || data.title !== label) && <strong title={data.title}>{data.title || label}</strong>}
    {data.summary && <small className="muted">{data.summary}</small>}
    {data.status && <span className="wf-node-status">{statusLabel(data.status)}</span>}
    {data.kind === 'condition' && <div className="wf-port-labels">{data.outputs.map((port, i) => (port.id === 'true' || port.id === 'false') &&
      <span key={port.id} style={{ top: `${100 * (i + 1) / (data.outputs.length + 1)}%` }}>{portCaption(port.id)}</span>)}</div>}
    {data.outputs.map((port, i) => <Handle key={port.id} id={port.id} type="source" position={Position.Right} style={{ top: `${100 * (i + 1) / (data.outputs.length + 1)}%` }} />)}
  </div>
}
const nodeTypes = { workflow: WorkflowCard }
const emptySelection = new Set<string>()
interface EditorActions {
  selection: ReadonlySet<string>; edgeSelection: ReadonlySet<string>; select: (nodes?: Set<string>, edges?: Set<string>) => void
  connect: (connection: Connection) => void; delete: (nodes: string[], edges: string[]) => void; move: (positions: Map<string, Point>) => void
  viewport: (position: Viewport) => void
}
export function Graph({ definition, registry, dark, focus, invalid, run, actions, selectedNode, inspect }: {
  definition: Definition; registry: Descriptor[]; dark: boolean; focus?: { id: string }; invalid?: ReadonlySet<string>; run?: Run; actions?: EditorActions
  selectedNode?: string; inspect?: (id: string) => void
}) {
  const [instance, setInstance] = useState<ReactFlowInstance<Card, Edge>>()
  const [dragging, setDragging] = useState<Map<string, Point>>(() => new Map())
  const drag = useRef(dragging)
  const ports = useMemo(() => new Map(registry.map(item => [item.type, item])), [registry])
  const selection = actions?.selection ?? emptySelection
  const edgeSelection = actions?.edgeSelection ?? emptySelection
  const start = definition.nodes.find(node => node.type === 'start')
  const startReads = start?.config.resources
  const inputCount = useMemo(() => startInputRows(definition.inputs, startReads).length, [definition.inputs, startReads])
  const nodes = useMemo<Card[]>(() => definition.nodes.map(node => {
    const descriptor = ports.get(node.type) ?? (node.type === 'resource' ? legacyResourcePorts : builtin.get(node.type))
    const title = node.name || nodeInfo[node.type][0]
    return { id: node.id, type: 'workflow', position: dragging.get(node.id) ?? node.position, selected: selection.has(node.id) || selectedNode === node.id,
      deletable: node.type !== 'start', ariaLabel: title, data: { title, kind: node.type, inputs: node.inputs.length ? node.inputs : descriptor?.inputs ?? noPorts,
        outputs: node.outputs.length ? node.outputs : descriptor?.outputs ?? noPorts, status: run?.nodes[node.id]?.status, invalid: invalid?.has(node.id),
        summary: node.type === 'start' ? `${inputCount} 项输入` : undefined } }
  }), [definition.nodes, dragging, inputCount, invalid, ports, run?.nodes, selectedNode, selection])
  const edges = useMemo<Edge[]>(() => definition.edges.map(edge => {
    const source = edge.source_port ?? 'out'
    const branch = edge.branch ?? (source === 'true' || source === 'false' ? source : null)
    return { id: edge.id, source: edge.source, target: edge.target, sourceHandle: source, targetHandle: edge.target_port ?? 'in',
      label: branch ? portCaption(branch) : undefined, selected: edgeSelection.has(edge.id) }
  }), [definition.edges, edgeSelection])
  const actionsRef = useRef(actions)
  actionsRef.current = actions
  const changeNodes = useCallback<OnNodesChange<Card>>(changes => {
    const next = actionsRef.current
    if (!next) return
    let selected: Set<string> | undefined, moving: Map<string, Point> | undefined
    let finished = false
    for (const change of changes) {
      if (change.type === 'select') {
        selected ??= new Set(next.selection)
        if (change.selected) selected.add(change.id); else selected.delete(change.id)
      }
      if (change.type === 'position' && change.position) {
        moving ??= new Map(drag.current)
        moving.set(change.id, change.position)
        finished ||= change.dragging !== true
      }
    }
    if (selected) next.select(selected)
    if (moving) {
      if (finished) next.move(moving)
      drag.current = finished ? new Map() : moving
      setDragging(drag.current)
    }
  }, [])
  useEffect(() => {
    if (focus && instance) {
      const node = instance.getNode(focus.id)
      if (node) void instance.setCenter(node.position.x + (node.measured?.width ?? 150) / 2, node.position.y + (node.measured?.height ?? 66) / 2, { zoom: Math.max(0.85, instance.getZoom()), duration: 250 })
    }
  }, [focus, instance])
  const viewport = definition.layout.viewport
  const savedViewport = viewport && typeof viewport === 'object' && !Array.isArray(viewport) && typeof viewport.x === 'number' && typeof viewport.y === 'number' && typeof viewport.zoom === 'number'
    ? { x: viewport.x, y: viewport.y, zoom: viewport.zoom } : undefined
  return <div className="wf-canvas" aria-label={actions ? '工作流编辑画布' : '运行快照画布'}>
    <ReactFlow<Card, Edge> nodes={nodes} edges={edges} nodeTypes={nodeTypes} forceColorMode={dark ? 'dark' : 'light'} onInit={setInstance}
      defaultViewport={savedViewport} fitView={!savedViewport} fitViewOptions={{ padding: .28, maxZoom: 1.2 }} minZoom={.15} maxZoom={2.5}
      nodesDraggable={!!actions} nodesConnectable={!!actions} edgesReconnectable={false} elementsSelectable={!!actions}
      onNodeClick={(_, node) => inspect?.(node.id)} onNodesChange={changeNodes} onEdgesChange={changes => {
        if (!actions) return
        const selected = new Set(edgeSelection)
        let changed = false
        for (const change of changes) if (change.type === 'select') {
          changed = true
          if (change.selected) selected.add(change.id); else selected.delete(change.id)
        }
        if (changed) actions.select(undefined, selected)
      }}
      onConnect={actions?.connect} onDelete={actions ? ({ nodes, edges }) => actions.delete(nodes.map(node => node.id), edges.map(edge => edge.id)) : undefined}
      deleteKeyCode={actions ? ['Backspace', 'Delete'] : null} selectionOnDrag={!!actions} selectionMode={SelectionMode.Partial} panOnDrag={actions ? [1, 2] : true}
      isValidConnection={connection => {
        if (connection.source === connection.target || upstream(definition, connection.source).has(connection.target)) return false
        if (definition.edges.some(edge => edge.source === connection.source && edge.target === connection.target && (edge.source_port ?? 'out') === connection.sourceHandle && (edge.target_port ?? 'in') === connection.targetHandle)) return false
        const from = nodes.find(node => node.id === connection.source)?.data.outputs.find(port => port.id === connection.sourceHandle)
        const to = nodes.find(node => node.id === connection.target)?.data.inputs.find(port => port.id === connection.targetHandle)
        return !!from && !!to && (from.type === to.type || from.type === 'any' || to.type === 'any')
      }} onMoveEnd={(event, next) => { if (event) actions?.viewport(next) }}>
      <Background gap={19} size={1} /><Controls showInteractive={false} />
    </ReactFlow>
  </div>
}
export function connectionEdge(connection: Connection, id: string): WorkflowEdge {
  const source = connection.sourceHandle ?? 'out'
  return { id, source: connection.source, target: connection.target, source_port: source, target_port: connection.targetHandle ?? 'in', branch: source === 'true' || source === 'false' ? source : null }
}
