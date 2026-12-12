import { useId, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Plus, X } from 'lucide-react'
import { explain } from '../../shared/api'
import type { Collection } from '../../shared/workbench'
import { agent, configKey, providerName, providersKey } from '../agent/api'
import type { Value } from '../agent/api'
import { ConfigField, isEffortField, isModelField } from '../agent/Settings'
import { rolesQueryOptions } from '../roles/api'
import type { RoleOverrides } from '../roles/api'
import { RoleSelector } from '../roles/RoleSelector'
import { RoleOverridesEditor } from '../roles/RoleOverridesEditor'
import { RoleConfigPreview } from '../roles/RoleConfigPreview'
import type { Definition, Descriptor, InputType, Json, JsonMap, StartResource, WorkflowInput, WorkflowNode } from './api'
import { workflowKey, workflows } from './api'
import { inputLabels, InputSettings, NovelResourcePicker, refCategory, refValue, ResourceField, sameRef, VariablePicker } from './Fields'
import type { Resources } from './Fields'
import { bindDocumentInput, isDocumentInput, newId, nodeInfo, refList, startInputRows, startResources, text, upstream } from './model'

const selectors = { selected: '指定文档', total_outline: '总纲', chapter: '目标章节', chapter_outline: '目标章节细纲', chapter_volume: '目标章节所属分卷',
  volume_outline: '分卷大纲', previous_chapters: '前若干章节', adjacent_outlines: '相邻章节细纲', previous_volume: '前一分卷' }
const { selected: _selected, ...automaticSelectors } = selectors
const automaticReadSources: Partial<Record<keyof typeof selectors, string>> = {
  total_outline: '根据当前项目', chapter: '根据目标章节', chapter_outline: '根据目标章节',
  chapter_volume: '根据目标章节', volume_outline: '根据目标章节', previous_chapters: '根据目标章节',
}
const comparisons = { eq: '等于', ne: '不等于', gt: '大于', lt: '小于', gte: '大于等于', lte: '小于等于', contains: '包含', not_contains: '不包含', empty: '为空', not_empty: '不为空', true: '为真', false: '为假' }
const unary: Record<string, true> = { empty: true, not_empty: true, true: true, false: true }
const formats = { markdown: 'Markdown', text: '纯文本', json: '结构化 JSON' }
const reviewActions = { approve: '确认并继续', edit: '编辑后确认', revise: '退回修改', reject: '拒绝' }
const schemaTypes = ['string', 'number', 'integer', 'boolean', 'object', 'array', 'null', 'resource', 'artifact', 'any']
export type ConfigChange = (key: string, value?: Json) => void

function Select({ label, value, options, change }: { label: string; value: string; options: Record<string, string>; change: (value: string) => void }) {
  return <label className="wf-field">{label}<select value={value} onChange={event => change(event.target.value)}>
    {Object.entries(options).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label>
}
function NumberField({ label, value, change, min = 0, max }: { label: string; value?: Json; change: (value?: number) => void; min?: number; max?: number }) {
  return <label className="wf-field">{label}<input type="number" min={min} max={max} step={1} value={text(value)} onChange={event => {
    if (!event.target.value) change(undefined)
    else if (event.target.validity.valid) change(event.target.valueAsNumber)
  }} /></label>
}
function Expression({ definition, node, value, change, label, rows, literal, allowNewDocumentRead }: {
  definition: Definition; node: string; value?: Json; change: (value?: Json, read?: StartResource) => void; label: string; rows?: number; literal?: boolean; allowNewDocumentRead?: boolean
}) {
  const input = useRef<HTMLInputElement | HTMLTextAreaElement | null>(null)
  const [draft, setDraft] = useState<string>()
  const display = draft ?? text(value)
  function write(next: string, read?: StartResource) {
    setDraft(next)
    if (!next.length) { change(undefined); return }
    if (literal) {
      try { change(JSON.parse(next) as Json, read); return } catch { /* A non-JSON operand is plain text. */ }
    }
    change(next, read)
  }
  const props = { value: display, onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => write(event.target.value), onBlur: () => setDraft(undefined) }
  return <div className="wf-stack wf-expression"><label className="wf-field">{label}{rows ? <textarea ref={el => { input.current = el }} rows={rows} {...props} /> : <input ref={el => { input.current = el }} {...props} />}</label>
    <VariablePicker definition={definition} node={node} allowNewDocumentRead={allowNewDocumentRead} insert={(reference, read) => {
      const field = input.current
      const start = field?.selectionStart ?? display.length, end = field?.selectionEnd ?? start
      write(display.slice(0, start) + reference + display.slice(end), read); field?.focus()
      requestAnimationFrame(() => field?.setSelectionRange(start + reference.length, start + reference.length))
    }} /></div>
}
function RefExpression({ definition, node, value, change, label, resources, collection, multiple }: {
  definition: Definition; node: string; value?: Json; change: (value?: Json) => void; label: string; resources: Resources; collection?: Collection; multiple?: boolean
}) {
  const [mode, setMode] = useState<'resource' | 'variable'>()
  const usingVariable = mode ? mode === 'variable' : typeof value === 'string'
  return <div className="wf-group wf-stack"><div className="wf-actions" role="group" aria-label={`${label}来源`}>
    <button type="button" aria-pressed={!usingVariable} onClick={() => { if (usingVariable) change(undefined); setMode('resource') }}>指定资源</button>
    <button type="button" aria-pressed={usingVariable} onClick={() => { if (!usingVariable) change(undefined); setMode('variable') }}>变量引用</button></div>
    {usingVariable ? <Expression definition={definition} node={node} label={label} value={value} change={change} /> : <ResourceField project={definition.project_id} resources={resources}
      collection={collection} label={label} value={value} change={change} multiple={multiple} />}
  </div>
}
function DocumentReadSettings({ definition, node, value, resources, automatic, change }: {
  definition: Definition; node: string; value: JsonMap; resources: Resources; automatic: boolean; change: (config: JsonMap) => void
}) {
  const selector = text(value.selector ?? 'selected')
  const byVolume = selector === 'volume_outline' || selector === 'previous_volume'
  const hasCount = selector === 'previous_chapters' || selector === 'adjacent_outlines' || selector === 'previous_volume'
  const set: ConfigChange = (key, entry) => {
    const next = { ...value }
    if (entry === undefined) delete next[key]
    else next[key] = entry
    change(next)
  }
  const refs = (key: string, label: string, collection?: Collection) => <RefExpression key={key} definition={definition} node={node} resources={resources}
    collection={collection} multiple={key === 'reference'} label={label} value={value[key]} change={entry => set(key, entry)} />
  return <>
    {!automatic && <>
      <Select label="读取方式" value={selector} options={selectors} change={entry => {
        const next: JsonMap = { ...value, selector: entry }
        if (entry !== 'selected') delete next.reference
        if (entry === 'selected' || entry === 'total_outline') delete next.chapter
        if (entry !== 'volume_outline' && entry !== 'previous_volume') delete next.volume
        if (entry !== 'previous_chapters' && entry !== 'adjacent_outlines' && entry !== 'previous_volume') delete next.count
        if (entry === 'previous_volume' && typeof next.count === 'number' && next.count > 3) next.count = 3
        change(next)
      }} />
      {selector === 'selected' && refs('reference', '要读取的文档')}
      {selector !== 'selected' && selector !== 'total_outline' && refs('chapter', '目标章节', 'chapters')}
      {byVolume && refs('volume', '目标分卷（可代替目标章节）', 'volumes')}
    </>}
    {hasCount && <NumberField label="章节数量" min={1} max={selector === 'previous_volume' ? 3 : 50} value={value.count} change={entry => set('count', entry)} />}
    <label className="wf-check"><input type="checkbox" checked={value.summary === true} onChange={event => set('summary', event.target.checked)} /> 仅读取已有摘要</label>
  </>
}

function StartInputs({ definition, node, resources, change }: {
  definition: Definition; node: WorkflowNode; resources: Resources; change: (inputs: WorkflowInput[], reads: StartResource[]) => void
}) {
  const [adding, setAdding] = useState<'types' | 'document' | 'automatic'>()
  const [editing, setEditing] = useState<string>()
  const { inputs, project_id: project } = definition
  const automaticChapterReads = node.config.refresh_resources === true &&
    inputs.some(field => field.id === 'chapter' && field.type === 'chapter' && field.required && !field.multiple)
  const reads = startResources(node.config.resources)
  const rows = startInputRows(inputs, node.config.resources)
  const names = new Set(rows.map(row => row.kind === 'field' ? row.field.label : row.read.name))
  const selected = reads.flatMap(read => (read.selector ?? 'selected') === 'selected' ? refList(read.reference) : [])
  function uniqueName(title: string) {
    let name = title, suffix = 2
    while (names.has(name)) name = `${title} (${suffix++})`
    return name
  }
  function addField(type: InputType) {
    const field = { id: `input_${newId()}`, label: uniqueName(inputLabels[type]), type, required: false }
    change([...inputs, field], isDocumentInput(type) ? [...reads, bindDocumentInput(field)] : reads)
    setEditing(field.id)
    setAdding(undefined)
  }
  function updateRead(read: StartResource, patch: JsonMap) {
    change(inputs, reads.map(item => item.id === read.id ? { ...patch, id: read.id, name: text(patch.name ?? item.name) } : item))
  }
  function addRead(name: string, config: JsonMap, edit: boolean) {
    const read = { ...config, id: `resource_${newId()}`, name: uniqueName(name) }
    change(inputs, [...reads, read])
    if (edit) {
      setEditing(read.id)
      setAdding(undefined)
    }
  }
  const caption = (value: Json | undefined, name: string) => refList(value).map(ref => {
    const title = resources[ref.collection].find(item => item.id === ref.id)?.title
    const category = refCategory(ref)
    return <small className="muted" key={`${ref.collection}:${ref.id}`}>{title === name ? category : `${title ?? '未找到文档'} · ${category}`}</small>
  })
  return <section className="wf-stack" aria-label="工作流输入">
    <h3>输入（{rows.length}）</h3>
    <div className="wf-field">
      <div><button type="button" aria-expanded={!!adding} onClick={() => setAdding(adding ? undefined : 'types')}><Plus size={14} /> 添加输入</button></div>
      {adding === 'types' && <div className="wf-actions" role="group" aria-label="输入类型">
        {(['text', 'long_text', 'number', 'boolean', 'select', 'multiselect'] as const).map(type =>
          <button key={type} type="button" onClick={() => addField(type)}>{inputLabels[type]}</button>)}
        <button type="button" onClick={() => setAdding('document')}>文档</button>
      </div>}
      {(adding === 'document' || adding === 'automatic') && <>
        <Select label="文档来源" value={adding === 'automatic' ? 'automatic' : 'fixed'}
          options={{ fixed: '固定文档', runtime: '运行时选择', automatic: '自动读取' }}
          change={mode => mode === 'runtime' ? addField('resource') : setAdding(mode === 'automatic' ? 'automatic' : 'document')} />
        {adding === 'document' ? <NovelResourcePicker project={project} close={() => setAdding(undefined)}
          choose={entry => addRead(entry.title, { selector: 'selected', reference: [refValue(entry)] }, false)}
          disabled={entry => selected.some(ref => sameRef(ref, entry))} /> :
          <Select label="读取方式" value="" options={{ '': '选择读取方式', ...automaticSelectors }} change={selector => {
            if (selector) addRead(automaticSelectors[selector as keyof typeof automaticSelectors], { selector }, true)
          }} />}
      </>}
    </div>
    {rows.map(row => {
      if (row.kind === 'field') {
        const { field } = row
        const name = field.label || field.id
        const document = isDocumentInput(field.type)
        return <fieldset key={field.id} className="wf-group wf-stack"><legend>{name}</legend>
          <small className="muted">{document ? '文档 · 运行时选择' : inputLabels[field.type]}{field.required ? ' · 必填' : ''}</small>
          {automaticChapterReads && row.reads.some(read => read.selector === 'chapter') &&
            <small className="muted">正文 · 自动读取 / 根据目标章节</small>}
          {document && caption(field.default, name)}
          <div><button type="button" aria-label={`移除 ${name}`} onClick={() => change(inputs.filter(item => item !== field),
            reads.filter(read => !row.reads.includes(read)))}><X size={14} /> 移除</button></div>
          <details className="wf-stack" open={editing === field.id || undefined}><summary>编辑输入</summary>
            <InputSettings input={field} project={project} resources={resources}
              change={patch => change(inputs.map(item => item === field ? { ...field, ...patch } : item), reads)} />
            {row.reads.map(read => <label key={read.id} className="wf-check"><input type="checkbox" checked={read.summary === true}
              onChange={event => updateRead(read, { ...read, summary: event.target.checked })} /> 仅读取已有摘要{row.reads.length > 1 ? `（${read.name}）` : ''}</label>)}
          </details>
        </fieldset>
      }
      const { read } = row, name = read.name || '文档'
      const selector = (read.selector ?? 'selected') as keyof typeof selectors
      const automaticSource = automaticChapterReads ? automaticReadSources[selector] : undefined
      return <fieldset key={read.id} className="wf-group wf-stack"><legend>{name}</legend>
        <small className="muted">文档 · {selector === 'selected' ? '固定文档' : selectors[selector]}</small>
        {automaticSource && <small className="muted">自动读取 / {automaticSource}</small>}
        {selector === 'selected' && caption(read.reference, name)}
        <div><button type="button" aria-label={`移除 ${name}`} onClick={() => change(inputs, reads.filter(item => item !== read))}><X size={14} /> 移除</button></div>
        <details className="wf-stack" open={editing === read.id || undefined}><summary>编辑输入</summary>
          <label className="wf-field">显示名称<input value={read.name} onChange={event => updateRead(read, { ...read, name: event.target.value })} /></label>
          <DocumentReadSettings definition={definition} node={node.id} resources={resources} value={read}
            automatic={!!automaticSource} change={config => updateRead(read, config)} />
        </details>
      </fieldset>
    })}
  </section>
}

function AgentConfig({ project, values, change }: { project: string; values: JsonMap; change: ConfigChange }) {
  const providers = useQuery({ queryKey: providersKey, queryFn: ({ signal }) => agent.providers(signal), retry: false })
  const id = text(values.provider)
  const provider = providers.data?.find(item => item.id === id)
  const config = useQuery({ queryKey: configKey(project, id, 'project'), queryFn: ({ signal }) => agent.config(project, id, 'project', signal), enabled: !!provider, retry: false })
  const models = useQuery({ queryKey: ['agent', project, 'models', id, null], queryFn: ({ signal }) => agent.models(project, id, undefined, signal), enabled: false, retry: false })
  const fields = config.data?.fields ?? provider?.fields ?? []
  const model = fields.find(isModelField), effort = fields.find(isEffortField)
  const permissions = fields.filter(field => ['mode', 'approvalMode', 'approvalPolicy', 'sandbox'].includes(field.id))
  const permission = values.permission && typeof values.permission === 'object' && !Array.isArray(values.permission) ? values.permission : {}
  const effective = (field: string, override?: Json): Value | undefined => typeof override === 'string' || typeof override === 'number' || typeof override === 'boolean' ? override : config.data?.effective[field]
  return <div className="wf-stack">
    <label className="wf-field">Agent 适配器<select value={id} onChange={event => change('provider', event.target.value || undefined)}>
      <option value="">请选择 Agent</option>{id && !provider && <option value={id}>{providerName(id)}</option>}
      {providers.data?.map(entry => <option key={entry.id} value={entry.id}>{providerName(entry.id)}{!entry.available ? '（不可用）' : ''}</option>)}</select></label>
    {providers.isError && <p className="error-text" role="alert">{explain(providers.error)} <button type="button" onClick={() => void providers.refetch()}>重新读取 Agent</button></p>}
    {provider && !provider.available && <p className="error-text">当前 Agent 不可用，请在 Agent 设置中检查。</p>}
    {model && <div className="wf-field"><strong>{model.label}</strong><ConfigField field={model} models={models.data?.models} value={effective(model.id, values.model)} change={value => change('model', value)} />
      <div className="wf-actions"><button type="button" disabled={!provider?.available || models.isFetching} onClick={() => void models.refetch()}>读取模型目录</button>
        {values.model !== undefined && <button type="button" onClick={() => change('model')}>继承模型</button>}</div></div>}
    {models.isError && <p className="error-text" role="alert">{explain(models.error)}</p>}
    {effort && <div className="wf-field"><strong>{effort.label}</strong><ConfigField field={effort} models={models.data?.models} model={model ? text(effective(model.id, values.model)) : undefined}
      value={effective(effort.id, values.thinking)} change={value => change('thinking', value)} />
      {values.thinking !== undefined && <button type="button" onClick={() => change('thinking')}>继承思考强度</button>}</div>}
    {permissions.length > 0 && <fieldset className="wf-group wf-stack"><legend>Provider 原生权限</legend>{permissions.map(field => <div key={field.id} className="wf-field">
      <strong>{field.label}</strong><ConfigField field={field} value={effective(field.id, permission[field.id] ?? (permissions.length === 1 ? values.permission : undefined))} change={value => {
        const next = { ...permission }
        if (value === undefined) delete next[field.id]
        else next[field.id] = value
        change('permission', Object.keys(next).length ? next : undefined)
      }} />{field.description && <small>{field.description}</small>}
      {(Object.hasOwn(permission, field.id) || (permissions.length === 1 && typeof values.permission === 'string')) && <button type="button" onClick={() => {
        const next = { ...permission }; delete next[field.id]; change('permission', Object.keys(next).length ? next : undefined)
      }}>继承{field.label}</button>}
    </div>)}</fieldset>}
  </div>
}
function AgentSkill({ project, value, change }: { project: string; value: string; change: (value?: string) => void }) {
  const hint = useId()
  const skills = useQuery({ queryKey: [...workflowKey(project), 'skills'], queryFn: ({ signal }) => workflows.skills(project, signal), staleTime: 0 })
  const options = skills.isError ? undefined : skills.data
  const redactedSkill = '/'
  const selected = /[/\\]/.test(value) ? redactedSkill : value
  const selectedName = selected === redactedSkill ? '无效的 Skill 标识' : value
  const unmatched = !!value && !options?.some(skill => skill.id === value)
  const missing = unmatched && !!options
  const empty = options?.length === 0
  return <div className="wf-stack">
    <label className="wf-field">选择 Skill<select value={selected} aria-describedby={hint}
      onChange={event => { if (event.target.value !== redactedSkill) change(event.target.value || undefined) }}>
      <option value="">不指定</option>
      {unmatched && <option value={selected}>{selectedName}{missing && '（未找到）'}</option>}
      {options?.map(skill => <option key={skill.id} value={skill.id}>{skill.name}</option>)}
    </select></label>
    {skills.isPending && <small role="status" className="muted">正在读取工作台 Skill 列表…</small>}
    {skills.isError && <p role="alert" className="error-text">无法读取工作台 Skill 列表。 <button type="button" disabled={skills.isFetching}
      onClick={() => void skills.refetch()}>重试读取 Skill 列表</button></p>}
    {empty && <small className="muted">工作台没有可选 Skill。</small>}
    {missing && <small className="muted">当前 Skill 未找到，选择已保留。</small>}
    <small id={hint} className="muted">
      来源：工作台根目录的 <code>.agents/skills/&lt;名称&gt;/SKILL.md</code>（所有小说共用）
    </small>
  </div>
}
type RoleResourceFields = 'chapter' | 'volume' | 'resourceRefs'
type NodeRoleOverrides = Omit<RoleOverrides, RoleResourceFields> & Partial<Record<RoleResourceFields, Json>>
function nodeRoleOverrides(value?: Json): NodeRoleOverrides {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as NodeRoleOverrides : {}
}
function schemaFields(value?: Json): Record<string, string> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? Object.fromEntries(Object.entries(value).filter((entry): entry is [string, string] => typeof entry[1] === 'string')) : {}
}
function RoleAgentConfig({ definition, node, resources, change }: {
  definition: Definition; node: WorkflowNode; resources: Resources; change: ConfigChange
}) {
  const projectId = definition.project_id
  const roles = useQuery(rolesQueryOptions())
  const roleId = text(node.config.roleId)
  const role = roles.data?.find(item => item.id === roleId)
  const { chapter, volume, resourceRefs, ...overrides } = nodeRoleOverrides(node.config.roleOverrides)
  const literalRefs = (raw?: Json) => refList(raw).filter(ref => !ref.id.includes('{{'))
  const chapterRef = literalRefs(chapter).find(ref => ref.collection === 'chapters')
  const volumeRef = literalRefs(volume).find(ref => ref.collection === 'volumes')
  const refs = [...literalRefs(node.config.references), ...literalRefs(resourceRefs)]
  const legacyTimeout = node.strategy.timeout_seconds
  const timeout = overrides.timeout === undefined && Number.isInteger(legacyTimeout) ? legacyTimeout : overrides.timeout
  const preview = { ...overrides, timeout, chapter: chapterRef, volume: volumeRef, resourceRefs: refs.length ? refs : undefined }
  const dynamic = [chapter, volume, resourceRefs, node.config.references].some(raw => raw !== undefined && text(raw).includes('{{'))
  const resourceOverrides = {
    ...(chapter === undefined ? {} : { chapter }), ...(volume === undefined ? {} : { volume }),
    ...(resourceRefs === undefined ? {} : { resourceRefs }),
  }
  const setOverrides = (next: NodeRoleOverrides) => change('roleOverrides', Object.keys(next).length ? next as Json : undefined)
  return <section className="wf-stack" aria-label="Agent 角色配置">
    <RoleSelector value={roleId} projectId={projectId} roles={roles.data} onChange={id => change('roleId', id)} />
    {roleId && !role && roles.isSuccess && <p className="error-text" role="alert">引用的角色已删除或不存在；请选择其他角色。</p>}
    {role && <>
      <RoleOverridesEditor role={role} projectId={projectId} value={overrides} resourceSelectors={false}
        onChange={({ chapter: _chapter, volume: _volume, resourceRefs: _refs, ...next }) => setOverrides({ ...next, ...resourceOverrides })} />
      <fieldset className="wf-group wf-stack"><legend>角色资源上下文与覆盖</legend>
        {([
          ['chapter', '角色目标章节', 'chapters'],
          ['volume', '角色目标分卷', 'volumes'],
          ['resourceRefs', '节点额外角色资源', undefined],
        ] as const).map(([key, label, collection]) => <RefExpression key={key} definition={definition} node={node.id}
          label={label} resources={resources} collection={collection} multiple={key === 'resourceRefs'} value={resourceOverrides[key]}
          change={value => {
            const next = { ...overrides, ...resourceOverrides }
            if (value === undefined) delete next[key]
            else next[key] = value
            setOverrides(next)
          }} />)}
        <small className="muted">章节、分卷留空：继承同名工作流输入</small>
        {Object.keys(resourceOverrides).length > 0 && <div><button type="button" onClick={() => setOverrides({})}>清除所有节点角色覆盖</button></div>}
      </fieldset>
      {dynamic && <p className="muted">变量资源：运行时解析</p>}
      <RoleConfigPreview roleId={roleId} projectId={projectId} overrides={preview} />
      {(overrides.format === undefined ? role.format : overrides.format) === 'json' &&
        <NamedFields label="添加 JSON 字段" value={schemaFields(node.config.schema)} change={value => change('schema', value)} />}
    </>}
  </section>
}
function Conditions({ definition, node, change }: { definition: Definition; node: WorkflowNode; change: ConfigChange }) {
  const raw = node.config.conditions
  const rules = Array.isArray(raw) ? raw.filter((item): item is JsonMap => !!item && typeof item === 'object' && !Array.isArray(item)) : []
  const update = (index: number, patch: JsonMap) => change('conditions', rules.map((rule, i) => index === i ? { ...rule, ...patch } : rule))
  return <div className="wf-stack">
    <Select label="组合方式" value={text(node.config.operator ?? 'and')} options={{ and: 'AND · 全部满足', or: 'OR · 任一满足' }} change={value => change('operator', value)} />
    {rules.map((rule, index) => <fieldset className="wf-group wf-stack" key={index}><legend>条件 {index + 1}</legend>
      <Expression definition={definition} node={node.id} label="左值" value={rule.left} change={value => update(index, { left: value === undefined ? '' : value })} literal />
      <Select label="比较运算" value={text(rule.op ?? 'eq')} options={comparisons} change={op => update(index, { op })} />
      {!Object.hasOwn(unary, text(rule.op)) && <Expression definition={definition} node={node.id} label="右值（支持 JSON 字面量）" value={rule.right} change={value => update(index, { right: value === undefined ? '' : value })} literal />}
      <button type="button" onClick={() => change('conditions', rules.filter((_, i) => index !== i))}><X size={14} /> 删除条件</button>
    </fieldset>)}
    <div><button type="button" onClick={() => change('conditions', [...rules, { left: '', op: 'eq', right: '' }])}><Plus size={14} /> 添加条件</button></div>
  </div>
}
export function NamedFields({ value, change, label, definition }: {
  value: Record<string, string>; change: (next: Record<string, string>) => void; label: string; definition?: Definition
}) {
  return <div className="wf-stack" role="group" aria-label={label}>
    {Object.entries(value).map(([key, entry], index) => <fieldset key={index} className="wf-group wf-stack"><legend>{key}</legend>
      <label className="wf-field">名称<input key={key} defaultValue={key} onBlur={event => {
        const name = event.target.value.trim()
        if (!name || (name !== key && Object.hasOwn(value, name))) { event.target.value = key; return }
        if (name !== key) change(Object.fromEntries(Object.entries(value).map(([id, val]) => [id === key ? name : id, val])))
      }} /></label>
      {definition ? <><label className="wf-field">输出引用<input value={entry} onChange={event => change({ ...value, [key]: event.target.value })} /></label>
        <VariablePicker definition={definition} insert={reference => change({ ...value, [key]: reference })} /></> : <Select label="字段类型" value={entry} options={Object.fromEntries(schemaTypes.map(type => [type, type]))} change={type => change({ ...value, [key]: type })} />}
      <button type="button" onClick={() => { const next = { ...value }; delete next[key]; change(next) }}><X size={14} /> 删除字段</button></fieldset>)}
    <div><button type="button" onClick={() => {
      let index = Object.keys(value).length + 1
      while (Object.hasOwn(value, `field_${index}`)) index++
      change({ ...value, [`field_${index}`]: definition ? '' : 'string' })
    }}><Plus size={14} /> {label}</button></div>
  </div>
}
export function NodeConfig({ definition, node, descriptor, resources, change, changeInputs }: {
  definition: Definition; node: WorkflowNode; descriptor?: Descriptor; resources: Resources
  change: (patch: Partial<WorkflowNode>, read?: StartResource) => void
  changeInputs: (inputs: WorkflowInput[], reads: StartResource[]) => void
}) {
  const config = node.config
  const usesRole = node.type === 'agent' && Object.hasOwn(config, 'roleId')
  const set = (key: string, value?: Json, read?: StartResource) => {
    const next = { ...config }
    if (value === undefined) delete next[key]
    else next[key] = value
    change({ config: next }, read)
  }
  const expression = (id: string, label: string, rows?: number, literal?: boolean) => <Expression key={id} definition={definition} node={node.id} value={config[id]} change={(value, read) => set(id, value, read)} label={label} rows={rows} literal={literal} allowNewDocumentRead />
  const refs = (id: string, label: string, collection?: Collection, multiple?: boolean) => <RefExpression key={id} definition={definition} node={node.id} resources={resources} collection={collection} multiple={multiple} value={config[id]} change={value => set(id, value)} label={label} />
  const mode = text(config.mode ?? 'artifact')
  const parents = node.type === 'review' || node.type === 'prompt' ? upstream(definition, node.id) : undefined
  const missing = new Set<string>()
  const preview = node.type === 'prompt' ? text(config.template).replace(/\{\{([\s\S]*?)\}\}|\{\{/g, (whole, expression?: string) => {
    const path = expression?.trim() ?? ''
    const [scope, id, ...rest] = path.split('.')
    const input = scope === 'inputs' ? definition.inputs.find(item => item.id === id) : undefined
    const known = !path.split('.').some(part => part.startsWith('__')) && (
      !!input || scope === 'nodes' && rest[0] === 'output' && parents?.has(id) ||
      scope === 'variables' && definition.edges.some(edge => edge.target === node.id && (edge.target_port ?? 'in') === id)
    )
    if (!known) missing.add(path || '空表达式或缺少右括号')
    if (!input || input.default == null) return whole
    let value: Json | undefined = input.default
    for (const key of rest) {
      value = Array.isArray(value) && /^\d+$/.test(key) ? value[Number(key)]
        : value && typeof value === 'object' && Object.hasOwn(value, key) ? (value as JsonMap)[key] : undefined
    }
    return value === undefined ? whole : text(value)
  }) : ''
  const identity = <label className="wf-field">节点名称<input value={node.name} onChange={event => change({ name: event.target.value })} /></label>
  if (node.type === 'start') return <div className="wf-stack">
    <h2>{nodeInfo.start[0]}</h2>
    <StartInputs definition={definition} node={node} resources={resources} change={changeInputs} />
    <details className="wf-stack"><summary>高级配置</summary>{identity}</details>
  </div>
  return <div className="wf-stack">
    <h2>{descriptor?.name ?? nodeInfo[node.type][0]}</h2>{identity}
    {node.type === 'prompt' && <>{expression('template', '提示词模板', 8)}
      {!!missing.size && <p className="error-text">未定义或不在上游的变量：{[...missing].join('、')}</p>}
      <details><summary>提示词预览（使用输入默认值）</summary><pre>{preview || '没有提示词。'}</pre></details></>}
    {node.type === 'agent' && <>
      <Select label="Agent 配置模式" value={usesRole ? 'role' : 'manual'} options={{ manual: '手动配置', role: '角色配置' }} change={value => {
        if (value === 'role') set('roleId', '')
        else {
          const { roleId: _roleId, roleOverrides: _roleOverrides, ...manual } = config
          change({ config: { ...manual, provider: manual.provider ?? descriptor?.fields.find(field => field.id === 'provider')?.default ?? 'agy' } })
        }
      }} />
      {usesRole ? <RoleAgentConfig key={`${node.id}:${text(config.roleId)}`} definition={definition} node={node} resources={resources}
        change={(key, value) => {
          if (key === 'roleId') {
            const { roleOverrides: _previous, ...next } = config
            change({ config: { ...next, roleId: value ?? '' } })
          } else set(key, value)
        }} /> : <AgentConfig project={definition.project_id} values={config} change={(key, value) => {
        if (key === 'provider' && value !== config.provider) {
          const { model: _model, thinking: _thinking, permission: _permission, provider: _provider, skill: _skill, ...next } = config
          change({ config: value === undefined ? next : { ...next, provider: value } })
        } else set(key, value)
      }} />}{expression('prompt', '任务提示词 / 输入变量', 5)}
      {!usesRole && config.provider === 'agy' && <AgentSkill project={definition.project_id} value={typeof config.skill === 'string' ? config.skill : ''} change={value => set('skill', value)} />}
      {(!usesRole || config.references !== undefined) && refs('references', 'Agent 引用资源', undefined, true)}
      {!usesRole && <><Select label="输出格式" value={text(config.format ?? 'markdown')} options={formats} change={value => set('format', value)} />
        {config.format === 'json' && <NamedFields label="添加 JSON 字段" value={schemaFields(config.schema)} change={value => set('schema', value)} />}</>}
      <Select label="会话策略" value={text(config.session ?? 'independent')} options={{ independent: '独立会话', shared: '工作流内共享会话' }} change={value => set('session', value)} />
      {config.session === 'shared' && <label className="wf-field">共享会话标识<input value={text(config.session_key)} onChange={event => set('session_key', event.target.value)} /><small>共享要求：角色、指令、Skills、Provider 和原生配置兼容</small></label>}</>}
    {node.type === 'condition' && <Conditions definition={definition} node={node} change={set} />}
    {node.type === 'review' && <>{expression('content', '待审阅内容（留空使用上游输入）', 3, true)}{expression('reference', '对照原文（文本、命名 Markdown 段落或变量）', 3, true)}{refs('resources', '审阅相关小说资源', undefined, true)}
      <Select label="退回修改的上游 Agent" value={text(config.revision_node)} options={{ '': '不退回', ...Object.fromEntries(definition.nodes.filter(item => item.type === 'agent' && parents?.has(item.id)).map(item => [item.id, item.name])) }} change={value => set('revision_node', value || undefined)} />
      <NumberField label="最大修改次数" value={config.max_revisions} change={value => set('max_revisions', value)} />
      <fieldset className="wf-group"><legend>允许的审阅操作</legend>{Object.entries(reviewActions).map(([action, label]) => {
        const actions = Array.isArray(config.actions) ? config.actions : Object.keys(reviewActions)
        return <label key={action} className="wf-check"><input type="checkbox" checked={actions.includes(action)} onChange={event => set('actions', event.target.checked ? [...actions, action] : actions.filter(item => item !== action))} /> {label}</label>
      })}</fieldset></>}
    {node.type === 'output' && <>{expression('content', '产物内容（留空使用上游输入）', 3, true)}
      <label className="wf-field">产物名称<input value={text(config.name)} onChange={event => set('name', event.target.value || undefined)} /></label>
      <label className="wf-field">产物类型<input placeholder="例如：chapter_draft / consistency_report" value={text(config.type)} onChange={event => set('type', event.target.value || undefined)} /></label>
      <Select label="内容格式" value={text(config.format)} options={{ '': '按内容自动选择', ...formats }} change={value => set('format', value || undefined)} />
      <Select label="保存方式" value={mode} options={{ artifact: '仅工作流产物', draft: '保存为资源草稿', create: '确认后创建资源', update: '确认后更新正式资源' }} change={value => set('mode', value)} />
      {(mode === 'draft' || mode === 'update') && refs('target', '目标资源')}
      {mode === 'create' && <>{refs('target', '关联父级或大纲目标（可选）')}{expression('resource', '资源创建字段（JSON 对象或变量）', 3, true)}</>}
      <small className="muted">创建或更新正式资源必须在产物页明确确认。</small></>}
    {node.type === 'end' && expression('summary', '汇总结果（JSON 或变量，留空使用上游输入）', 4, true)}
    <details open={node.type === 'agent' || undefined} className="wf-stack"><summary>执行策略</summary>
      {node.type !== 'review' && (!usesRole || node.strategy.timeout_seconds != null) && <NumberField label={usesRole ? '既有节点超时（角色覆盖优先）' : '超时（秒）'} min={1}
        value={node.strategy.timeout_seconds} change={value => change({ strategy: { ...node.strategy, timeout_seconds: value } })} />}
      {node.type === 'agent' && <p className="muted">可能写入文件的轮次不自动重试；请先检查文件，再到运行页重试。</p>}
      <NumberField label="最大重试次数" value={node.strategy.max_retries} change={value => change({ strategy: { ...node.strategy, max_retries: value } })} />
      <Select label="节点失败时" value={node.strategy.on_failure ?? 'fail'} options={{ fail: '停止工作流', skip: '跳过节点' }} change={value => change({ strategy: { ...node.strategy, on_failure: value as 'fail' | 'skip' } })} />
    </details>
  </div>
}
