import { expect, it } from 'vitest'
import type { Definition, StartResource, WorkflowInput } from './api'
import { bindDocumentInput, builtinRegistry, cloneNodes, implicitDocumentAgents, newDefinition, newNode, startInputRows, upstream } from './model'

function reviewGraph(): Definition {
  const base = newDefinition('book-a', '原始模板')
  const [start, end] = base.nodes
  const writer = { ...newNode('agent', { x: 30, y: 50 }), id: 'writer', name: '写手' }
  const review = {
    ...newNode('review', { x: 130, y: 50 }), id: 'review', name: '审阅',
    config: { content: '{{ nodes.writer.output.body }}', reference: '{{nodes.outside.output}}', revision_node: 'writer',
      resources: ['{{nodes.writer.output.resource}}', '{{inputs.chapter}}'] },
  }
  return { ...base, nodes: [start, writer, review, end], edges: [
    { id: 'enter', source: start.id, target: writer.id },
    { id: 'internal', source: writer.id, target: review.id, source_port: 'out', target_port: 'draft' },
    { id: 'exit', source: review.id, target: end.id },
  ] }
}

it('copies a selected subgraph with stable internal links and rewrites only references to copied nodes', () => {
  const graph = reviewGraph()
  const { next, selection } = cloneNodes(graph, new Set(['writer', 'review']))
  const writer = next.nodes.find(node => node.name === '写手 副本')!
  const review = next.nodes.find(node => node.name === '审阅 副本')!
  expect(selection).toEqual(new Set([writer.id, review.id]))
  expect(selection.has('writer') || selection.has('review')).toBe(false)
  expect(review.config).toEqual({
    content: `{{ nodes.${writer.id}.output.body }}`, reference: '{{nodes.outside.output}}', revision_node: writer.id,
    resources: [`{{nodes.${writer.id}.output.resource}}`, '{{inputs.chapter}}'],
  })
  expect(next.edges.filter(edge => selection.has(edge.source) || selection.has(edge.target))).toMatchObject([
    { source: writer.id, target: review.id, source_port: 'out', target_port: 'draft' },
  ])
  expect(next.edges.find(edge => edge.source === writer.id)?.id).not.toBe('internal')
  expect(graph.nodes.find(node => node.id === 'review')?.config.revision_node).toBe('writer')
})

it('keeps node references when turning a template into a definition for another project', () => {
  const template = reviewGraph()
  const copy = newDefinition('book-b', '我的改编', template)
  expect(copy).toMatchObject({ project_id: 'book-b', name: '我的改编', nodes: template.nodes, edges: template.edges })
  expect(copy.id).not.toBe(template.id)
  expect(template).toMatchObject({ project_id: 'book-a', name: '原始模板' })
})

it('limits variable choices to transitive upstream nodes, even while the edited graph contains a cycle', () => {
  const graph = reviewGraph()
  const [start, , , end] = graph.nodes
  graph.edges.push({ id: 'cycle', source: 'review', target: 'writer' })
  expect(upstream(graph, 'review')).toEqual(new Set(['writer', start.id]))
  expect(upstream(graph, end.id)).toEqual(new Set(['review', 'writer', start.id]))
})

it('offers an explicit artifact default and preserves false/zero registry defaults in new node configuration', () => {
  const spec = { type: 'output', name: '输出', category: '', description: '', icon: '', inputs: [], outputs: [], fields: [
    { id: 'preview', label: '预览', type: 'boolean', default: false },
    { id: 'limit', label: '上限', type: 'number', default: 0 },
    { id: 'content', label: '正文', type: 'text' },
  ] } as const
  const output = newNode('output', { x: 0, y: 0 }, { ...spec, inputs: [], outputs: [], fields: [...spec.fields] })
  expect(output.config).toEqual({ mode: 'artifact', preview: false, limit: 0 })
})

it('merges direct body reads into their runtime input without losing independent derived or fixed documents', () => {
  const chapter: WorkflowInput = { id: 'chapter', label: '目标章节', type: 'chapter', required: true }
  const people: WorkflowInput = { id: 'people', label: '相关人物', type: 'character', required: false, multiple: true }
  const draft: WorkflowInput = { id: 'draft', label: '创作要求', type: 'text', required: false, default: '' }
  const original = { id: 'original', name: '读取当前正文', selector: 'chapter', chapter: '{{ inputs.chapter }}' }
  const peopleRead = bindDocumentInput(people)
  const adjacent = { id: 'adjacent', name: '相邻细纲', selector: 'adjacent_outlines', chapter: '{{inputs.chapter}}' }
  const fixed = { id: 'fixed', name: '老船长', selector: 'selected', reference: [{ collection: 'characters', id: 'named-id' }] }
  expect(startInputRows([chapter, people, draft], [adjacent, original, peopleRead, fixed])).toEqual([
    { kind: 'field', field: chapter, reads: [original] },
    { kind: 'field', field: people, reads: [expect.objectContaining({ name: '相关人物', selector: 'selected', reference: '{{inputs.people}}' })] },
    { kind: 'field', field: draft, reads: [] },
    { kind: 'document', read: adjacent },
    { kind: 'document', read: fixed },
  ])
})

it('requires an explicit Agent prompt only when the default upstream value can include novel documents', () => {
  const graph = reviewGraph()
  const [start, , review, end] = graph.nodes
  const direct = { ...newNode('agent', { x: 0, y: 0 }), id: 'direct' }
  const implicit = { ...direct, id: 'implicit' }
  const explicit = { ...direct, id: 'explicit', config: { prompt: '{{variables.in}}' } }
  const afterPrompt = { ...direct, id: 'after_prompt' }
  const prompt = { ...newNode('prompt', { x: 0, y: 0 }), id: 'prompt', config: { template: '编写本章。' } }
  review.config = {}
  graph.nodes = [start, review, direct, implicit, explicit, prompt, afterPrompt, end]
  graph.edges = [
    { id: 'a', source: start.id, target: direct.id }, { id: 'b', source: start.id, target: review.id },
    { id: 'c', source: review.id, target: implicit.id }, { id: 'd', source: start.id, target: explicit.id },
    { id: 'e', source: start.id, target: prompt.id }, { id: 'f', source: prompt.id, target: afterPrompt.id },
  ]
  expect(implicitDocumentAgents(graph)).toEqual([])
  start.config.resources = [{ id: 'outline', name: '总纲', selector: 'total_outline' } satisfies StartResource]
  expect(implicitDocumentAgents(graph).map(node => node.id)).toEqual(['direct', 'implicit'])
})

it('uses the scoped Agent default instead of agy when a project registry is available', () => {
  const fallback = builtinRegistry.find(item => item.type === 'agent')!
  const scoped = { ...fallback, fields: [{ ...fallback.fields[0], default: 'codex' }] }
  expect(newNode('agent', { x: 0, y: 0 }, fallback).config.provider).toBe('agy')
  expect(newNode('agent', { x: 0, y: 0 }, scoped).config.provider).toBe('codex')
})
