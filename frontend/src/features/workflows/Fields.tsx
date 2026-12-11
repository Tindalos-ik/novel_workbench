import { useState } from 'react'
import { AtSign, X } from 'lucide-react'
import { ResourcePicker } from '../agent/Composer'
import type { AgentResource, ResourceRef } from '../agent/api'
import type { Collection, Resource } from '../../shared/workbench'
import type { Definition, InputType, Json, StartResource, WorkflowInput } from './api'
import { bindDocumentInput, documentCollections, isBlankInput, isDocumentInput, nodeInfo, refList, startInputRows, text, upstream } from './model'

const resourceCollections: [Collection, string][] = [
  ['chapters', '章节'], ['volumes', '分卷'], ['outlines', '大纲'], ['worldbuilding', '世界观'], ['characters', '人物'],
  ['timelines', '时间线'], ['foreshadowing', '伏笔'], ['corpus', '语料库'],
]
export const inputLabels: Record<InputType, string> = {
  text: '文本', long_text: '长文本', number: '数字', boolean: '布尔', select: '单选', multiselect: '多选', chapter: '章节', volume: '分卷',
  outline: '大纲', worldbuilding: '世界观', character: '人物', timeline: '时间线事件', foreshadowing: '伏笔', corpus: '语料库', resource: '文档',
}
export type Resources = Record<Collection, Resource[]>
export const refName = (resources: Resources, ref: ResourceRef) => resources[ref.collection].find(item => item.id === ref.id)?.title ?? `${ref.collection} · ${ref.id}`
export const refValue = (ref: ResourceRef): Json => ({ collection: ref.collection, id: ref.id })
export const sameRef = (a: ResourceRef, b: ResourceRef) => a.id === b.id && a.collection === b.collection
export const refCategory = (ref: ResourceRef) => resourceCollections.find(([id]) => id === ref.collection)?.[1]
const isEvent = (entry: AgentResource) => entry.kind === 'event'
export function NovelResourcePicker({ project, close, choose, disabled, collection: fixed, eventsOnly }: {
  project: string; close: () => void; choose: (entry: AgentResource) => void; disabled: (entry: AgentResource) => boolean; collection?: Collection; eventsOnly?: boolean
}) {
  const [collection, setCollection] = useState<Collection | ''>(fixed ?? '')
  const [term, setTerm] = useState('')
  const allowed = fixed ? resourceCollections.filter(([id]) => id === fixed) : resourceCollections
  return <ResourcePicker project={project} collection={fixed ?? collection} setCollection={setCollection} collections={allowed} term={term} setTerm={setTerm}
    close={close} choose={choose} disabled={disabled} filter={eventsOnly ? isEvent : undefined} showPaths={false} />
}
export function ResourceField({ project, resources, value, change, collection: fixed, multiple, eventsOnly, label }: {
  project: string; resources: Resources; value?: Json; change: (value?: Json) => void; collection?: Collection; multiple?: boolean; eventsOnly?: boolean; label: string
}) {
  const [open, setOpen] = useState(false)
  const selected = refList(value)
  function choose(entry: ResourceRef) {
    change(multiple ? [...selected.map(refValue), refValue(entry)] : refValue(entry))
    if (!multiple) setOpen(false)
  }
  return <div className="wf-field" role="group" aria-label={label}>
    <span>{label}</span>
    {selected.length > 0 && <ul className="agent-chips">{selected.map(ref => {
      const name = resources[ref.collection].find(item => item.id === ref.id)?.title ?? '未找到资源'
      const caption = `${name} · ${refCategory(ref)}`
      return <li key={`${ref.collection}:${ref.id}`}>{caption} <button type="button" className="icon-button" aria-label={`移除${caption}`} onClick={() => {
        const next = selected.filter(entry => !sameRef(entry, ref))
        change(next.length && multiple ? next.map(refValue) : undefined)
      }}><X size={13} /></button></li>
    })}</ul>}
    <div><button type="button" aria-expanded={open} onClick={() => setOpen(!open)}><AtSign size={14} /> {selected.length && !multiple ? '更换资源' : '选择资源'}</button></div>
    {open && <NovelResourcePicker project={project} collection={fixed} close={() => setOpen(false)} choose={choose}
      disabled={entry => selected.some(ref => sameRef(ref, entry))} eventsOnly={eventsOnly} />}
  </div>
}
export function InputValue({ field, value, change, project, resources, label = field.label || field.id, required = field.required }: {
  field: WorkflowInput; value?: Json; change: (entry: Json) => void; project: string; resources: Resources; label?: string; required?: boolean
}) {
  const collection = documentCollections[field.type]
  if (collection || field.type === 'resource') return <ResourceField project={project} resources={resources} collection={collection} eventsOnly={field.type === 'timeline'}
    multiple={field.multiple} label={label} value={value} change={entry => change(entry ?? (field.multiple ? [] : null))} />
  if (field.type === 'boolean') return <label className="wf-field">{label}<select value={value === undefined || value === null ? '' : String(value)} required={required}
    onChange={event => change(event.target.value === '' ? null : event.target.value === 'true')}><option value="">未指定</option><option value="true">是</option><option value="false">否</option></select></label>
  if (field.type === 'select' || field.type === 'multiselect') {
    const multiple = field.type === 'multiselect'
    return <label className="wf-field">{label}<select multiple={multiple} required={required}
      value={multiple ? Array.isArray(value) ? value.map(text) : [] : text(value)} onChange={event => change(multiple ? Array.from(event.currentTarget.selectedOptions, option => option.value) : event.target.value || null)}>
      {!multiple && <option value="">请选择</option>}{field.options?.map(option => <option key={option} value={option}>{option}</option>)}</select></label>
  }
  if (field.type === 'long_text') return <label className="wf-field">{label}<textarea rows={4} required={required} value={text(value)} onChange={event => change(event.target.value)} /></label>
  if (field.type === 'number') return <label className="wf-field">{label}<input type="number" step="any" required={required} value={text(value)} onChange={event => change(Number.isFinite(event.currentTarget.valueAsNumber) ? event.currentTarget.valueAsNumber : null)} /></label>
  return <label className="wf-field">{label}<input required={required} value={text(value)} onChange={event => change(event.target.value)} /></label>
}
export function InputSettings({ input, change, project, resources }: {
  input: WorkflowInput; change: (patch: Partial<WorkflowInput>) => void; project: string; resources: Resources
}) {
  const document = isDocumentInput(input.type)
  return <div className="wf-stack">
    <label className="wf-field">显示名称<input value={input.label} onChange={event => change({ label: event.target.value })} /></label>
    <label className="wf-field">{document ? '文档分类' : '类型'}<select value={input.type} onChange={event =>
      change({ type: event.target.value as InputType, default: undefined, multiple: document && input.multiple, options: undefined })}>
      {Object.entries(inputLabels).map(([key, label]) => isDocumentInput(key as InputType) === document
        ? <option key={key} value={key}>{key === 'resource' ? '全部文档' : label}</option> : null)}</select></label>
    {(input.type === 'select' || input.type === 'multiselect') && <label className="wf-field">候选项（每行一个）<Lines value={input.options ?? []} change={options => change({ options })} /></label>}
    <label className="wf-check"><input type="checkbox" checked={input.required} onChange={event => {
      const required = event.target.checked
      change({ required, ...(required && isBlankInput(input.default) && { default: null }) })
    }} /> 必填</label>
    {document && <label className="wf-check"><input type="checkbox" checked={!!input.multiple} onChange={event => {
      const multiple = event.target.checked
      const defaults = refList(input.default)
      change({ multiple, default: multiple ? defaults.map(refValue) : defaults.length ? refValue(defaults[0]) : null })
    }} /> 可选多个</label>}
    <InputValue project={project} resources={resources} field={input} value={input.default} required={false} label={document ? '默认文档' : '默认值'}
      change={value => change({ default: input.required && isBlankInput(value) ? null : value })} />
  </div>
}
function Lines({ value, change }: { value: string[]; change: (next: string[]) => void }) {
  const [draft, setDraft] = useState<string>()
  return <textarea rows={3} value={draft ?? value.join('\n')} onChange={event => {
    setDraft(event.target.value)
    change([...new Set(event.target.value.split('\n').map(line => line.trim()).filter(Boolean))])
  }} onBlur={() => setDraft(undefined)} />
}
export function VariablePicker({ definition, node, insert, allowNewDocumentRead }: {
  definition: Definition; node?: string; insert: (reference: string, read?: StartResource) => void; allowNewDocumentRead?: boolean
}) {
  const parents = node ? upstream(definition, node) : undefined
  const inputs = node ? [...new Set(definition.edges.filter(edge => edge.target === node).map(edge => edge.target_port ?? 'in'))] : []
  const visibleNodes = parents ? definition.nodes.filter(item => parents.has(item.id)) : definition.nodes
  const start = visibleNodes.find(item => item.type === 'start')
  const documents = start ? startInputRows(definition.inputs, start.config.resources).flatMap(row => {
    const reads = row.kind === 'field' ? row.reads : [row.read]
    const name = row.kind === 'field' ? row.field.label || row.field.id : row.read.name
    if (!reads.length && row.kind === 'field' && allowNewDocumentRead && isDocumentInput(row.field.type)) {
      return [<option key={row.field.id} value={`read:${row.field.id}`}>{name} · 正文</option>]
    }
    return reads.flatMap(read => {
      const base = `nodes.${start.id}.output.resources.${read.id}`
      const label = reads.length > 1 ? `${name} · ${read.name || (read.summary ? '摘要' : '全文')}` : name
      return [<option key={`${base}.content`} value={`${base}.content`}>{label} · {read.summary ? '摘要' : '正文'}</option>,
        <option key={`${base}.resources`} value={`${base}.resources`}>{label} · 文档列表</option>]
    })
  }) : []
  return <label className="wf-field wf-variable">插入变量<select value="" onChange={event => {
    const value = event.target.value
    if (value.startsWith('read:') && start) {
      const field = definition.inputs.find(input => input.id === value.slice(5))
      if (!field) return
      const read = bindDocumentInput(field)
      insert(`{{nodes.${start.id}.output.resources.${read.id}.content}}`, read)
    } else if (value) insert(`{{${value}}}`)
  }}>
    <option value="">选择工作流输入或上游输出</option>
    <optgroup label="工作流输入">{definition.inputs.map((input, index) =>
      <option key={index} value={`inputs.${input.id}`} disabled={!input.id}>{input.label || input.id}{isDocumentInput(input.type) ? ' · 文档引用' : ''}</option>)}</optgroup>
    {!!documents.length && <optgroup label="文档输入">{documents}</optgroup>}
    {inputs.length > 0 && <optgroup label="连线输入">{inputs.map(port => <option key={port} value={`variables.${port}`}>{port === 'in' ? '上游输入' : port}</option>)}</optgroup>}
    <optgroup label="节点输出">{visibleNodes.flatMap(item => {
      const base = `nodes.${item.id}.output`
      const fields = item.config.schema && typeof item.config.schema === 'object' && !Array.isArray(item.config.schema) ? Object.keys(item.config.schema) : []
      const name = item.name || nodeInfo[item.type][0]
      return [<option key={base} value={base}>{name} · 完整输出</option>, ...fields.map(field => <option key={`${base}.${field}`} value={`${base}.${field}`}>{name} · {field}</option>)]
    })}</optgroup>
  </select></label>
}
