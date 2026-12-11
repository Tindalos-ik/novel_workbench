import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, RefreshCw } from 'lucide-react'
import { explain } from '../../shared/api'
import { usePrompt } from '../../shared/Prompts'
import { agent, configKey, preferenceKey, providerName, providersKey } from './api'
import type { Config, Connection, Field, Model, Provider, Scope, Value, Values } from './api'

const scopeLabel: Record<Scope, string> = { global: '全局', project: '项目', session: '会话' }
const applyLabel = { immediate: '即时生效', nextTurn: '下轮生效', restart: '重连后生效', newSession: '新会话生效' }
const sourceLabel: Record<string, string> = { ...scopeLabel, default: '默认', native: '原生默认' }
const capabilityLabels: Record<string, string> = {
  streaming: '流式', modelSelection: '模型选择', modelSwitch: '切换模型', thinkingLevel: '思考强度', reasoningSummary: '公开摘要',
  tools: '工具', approval: '原生审批', contextUsage: '上下文计量', contextContents: '上下文内容', compact: '压缩', resume: '恢复',
  fork: '分支', interrupt: '取消', queue: '原生排队', steer: '追加到当前轮', fileReferences: '文件引用', images: '图片', usage: '用量', cost: '费用', rateLimits: '速率额度',
}
const checkLabels: Record<string, string> = { ready: '正常', unavailable: '不可用', failed: '失败', missing: '未找到', unchecked: '未检查', found: '已找到' }
const mainField = /^(model(?:_id)?|(?:thinking|reasoning)[_-]?(?:level|effort)|effort|(?:sandbox|approval|permission)(?:[_-]?(?:policy|mode))?|mode)$/i
export const isModelField = (field: Field) => /^(model|model[_-]?id)$/i.test(field.id)
export const isEffortField = (field: Field) => /^(?:effort|thought_level|thinking|(?:thinking|reasoning)[_-]?(?:level|effort))$/i.test(field.id)

export function ConfigField({ field, value, models, model, change }: { field: Field; value?: Value; models?: Model[]; model?: string; change: (value: Value | undefined) => void }) {
  const listId = useId()
  const options = isModelField(field) && models?.length ? models.map(m => ({ value: m.id, label: `${m.label}${m.isDefault ? '（默认）' : ''}` }))
    : isEffortField(field) && models?.find(m => m.id === model)?.efforts?.map(effort => ({ value: effort, label: effort })) || field.options
  const selected = String(value ?? '')
  if (field.type === 'boolean') return <input id={listId} type="checkbox" aria-label={field.label} checked={value === true} onChange={event => change(event.target.checked)} />
  if (field.type === 'integer' || field.type === 'number') return <input id={listId} type="number" aria-label={field.label} min={field.min} max={field.max}
    step={field.type === 'integer' ? 1 : 'any'} value={selected} onChange={event => change(Number.isFinite(event.target.valueAsNumber) ? event.target.valueAsNumber : undefined)} />
  if (field.type === 'select' || options?.length || isModelField(field)) return <>
    <select id={listId} aria-label={field.label} value={selected} onChange={event => change(event.target.value || undefined)}>
      <option value="">原生默认</option>
      {!!selected && !options?.some(option => option.value === selected) && <option value={selected}>{selected}</option>}
      {options?.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
    </select>
    {field.allowCustom && <details><summary>自定义{isModelField(field) ? '模型 ID' : field.label}</summary><input aria-label={`自定义${field.label}`} value={selected} onChange={event => change(event.target.value || undefined)} /></details>}
  </>
  return <input id={listId} aria-label={field.label} value={selected} onChange={event => change(event.target.value || undefined)} />
}

export function ConfigEditor({ project, target, scope, provider, liveFields }: { project?: string; target: string; scope: Scope; provider: Provider; liveFields?: Field[] }) {
  const key = configKey(project, target, scope)
  const config = useQuery({ queryKey: key, queryFn: ({ signal }) => agent.config(project, target, scope, signal), retry: false })
  const models = useQuery({ queryKey: ['agent', project, 'models', provider.id, scope === 'session' ? target : null],
    queryFn: ({ signal }) => agent.models(project!, provider.id, scope === 'session' ? target : undefined, signal), enabled: false, retry: false })
  const client = useQueryClient()
  const [draft, setDraft] = useState<Values | null>(null)
  const save = useMutation({ mutationFn: (values: Values) => agent.saveConfig(project, target, scope, values), onSuccess: (next: Config) => {
    void client.invalidateQueries({ queryKey: ['agent', 'config'] })
    client.setQueryData(key, next)
    setDraft(null)
  } })
  function modify(id: string, value?: Value) {
    const next = { ...(draft ?? config.data?.values) }
    if (value === undefined) delete next[id]
    else next[id] = value
    setDraft(next)
  }
  if (!config.data) return config.isError ? <p role="alert" className="error-text">{explain(config.error)} <button type="button" onClick={() => void config.refetch()}>重检配置</button></p> : <p role="status">正在读取{scopeLabel[scope]}配置…</p>
  const { fields, effective, values, sources } = config.data
  const visibleFields = liveFields ? [...fields.filter(field => !liveFields.some(live => live.id === field.id)), ...liveFields] : fields
  const layer = draft ?? values
  const shown = (field: Field) => layer[field.id] ?? (Object.hasOwn(values, field.id) && draft ? undefined : effective[field.id] ?? field.default ?? undefined)
  const modelField = visibleFields.find(isModelField)
  const model = modelField ? String(shown(modelField) ?? '') : undefined
  const hasAdvanced = visibleFields.some(field => field.advanced ?? !(mainField.test(field.id) || isEffortField(field)))
  const renderField = (field: Field) => <div key={field.id} className="agent-setting-field">
    <div className="agent-field-label"><strong>{field.label}</strong><small>{applyLabel[field.apply ?? 'restart']}</small></div>
    <ConfigField field={field} value={shown(field)} models={models.data?.models} model={model} change={value => modify(field.id, value)} />
    <small>{Object.hasOwn(layer, field.id) ? `${scopeLabel[scope]}覆盖` : (sourceLabel[sources[field.id]] ?? sources[field.id] ?? '继承原生配置')}{field.description ? ` · ${field.description}` : ''}
      {Object.hasOwn(layer, field.id) && <button type="button" className="compact-button" onClick={() => modify(field.id)}>恢复继承：{field.label}</button>}</small>
  </div>
  return <form className="dialog-form agent-config" onSubmit={event => { event.preventDefault(); if (draft) save.mutate(draft) }} aria-label={`${scopeLabel[scope]} Agent 配置`}>
    <fieldset disabled={save.isPending} className="agent-settings-stack">
      {!!modelField && project && provider.available && <div className="agent-toolbar">
        <button type="button" disabled={models.isFetching} onClick={() => void models.refetch()}>读取模型目录</button>
      </div>}
      {models.isError && <p className="error-text" role="alert">{explain(models.error)}</p>}
      {!visibleFields.length && <p className="muted">此适配器未声明可配置字段。</p>}
      {visibleFields.filter(field => !(field.advanced ?? !(mainField.test(field.id) || isEffortField(field)))).map(renderField)}
      {hasAdvanced && <details className="agent-detail"><summary>高级配置与安全参数</summary><div className="agent-settings-stack">
        {visibleFields.filter(field => field.advanced ?? !(mainField.test(field.id) || isEffortField(field))).map(renderField)}
      </div></details>}
      <p className="muted">优先级：默认 → 全局 → 项目 → 会话。</p>
      <div className="agent-toolbar">
        <button type="submit" className="primary-button" disabled={!draft}>保存{scopeLabel[scope]}配置</button>
        <button type="button" disabled={!Object.keys(values).length && !draft} onClick={() => save.mutate({})}>恢复{scopeLabel[scope]}默认</button>
        {save.isSuccess && !draft && <span role="status">已保存</span>}
      </div>
      {save.isError && <p role="alert" className="error-text">{explain(save.error)}</p>}
    </fieldset>
  </form>
}

function Installation({ provider }: { provider: Provider }) {
  const [path, setPath] = useState('')
  const [connection, setConnection] = useState<Connection>()
  const ask = usePrompt()
  const client = useQueryClient()
  const process = useMutation({ mutationFn: async (op: 'probe' | 'connect' | 'set' | 'auto') => {
    if (op === 'connect') { setConnection(await agent.connection(provider.id)); return }
    const next = op === 'probe' ? await agent.probe(provider.id) : await agent.executable(provider.id, op === 'set' ? path.trim() : null)
    setConnection(undefined)
    client.setQueryData<Provider[]>(providersKey, current => current?.map(item => item.id === next.id ? next : item))
    if (op !== 'probe') setPath('')
  } })
  const result = connection ?? provider.connection
  const installation = provider.available ? '可用' : provider.adapterAvailable ? '不可用' : '适配器未提供'
  async function change(op: 'set' | 'auto') {
    if (await ask({ title: op === 'set' ? '保存安装路径？' : '恢复自动发现？', action: op === 'set' ? '保存路径' : '恢复自动发现',
      description: op === 'set' ? '将使用此可执行文件启动 Agent。' : '清除手动路径，改回自动发现。' })) process.mutate(op)
  }
  return <section aria-label="Agent 安装与能力" className="agent-install agent-settings-stack">
    <dl className="agent-facts"><dt>安装状态</dt><dd>{installation} · {checkLabels[provider.probeStatus] ?? provider.probeStatus}</dd>
      <dt>可执行路径</dt><dd>{provider.path ?? '未发现'}</dd><dt>版本</dt><dd>{provider.version ?? '不可用'}</dd>
      <dt>原生连接</dt><dd>{result ? `${checkLabels[result.status]} · ${new Date(result.checkedAt).toLocaleString()}` : '未测试'}{result?.detail && <div>{result.detail}</div>}</dd></dl>
    <fieldset disabled={process.isPending} className="agent-settings-stack">
      <label className="agent-setting-field">手动安装路径<input value={path} placeholder="本机原生可执行程序的绝对路径" onChange={event => setPath(event.target.value)} /></label>
      <div className="agent-toolbar">
        <button type="button" disabled={!path.trim()} onClick={() => void change('set')}>保存安装路径</button>
        <button type="button" onClick={() => void change('auto')}>恢复自动发现</button>
        <button type="button" onClick={() => process.mutate('probe')}><RefreshCw size={13} /> 重检版本</button>
        <button type="button" disabled={!provider.available} onClick={() => process.mutate('connect')}>测试连接</button>
      </div>
    </fieldset>
    {process.isPending && <p role="status">正在检查本机程序…</p>}
    {process.isError && <p role="alert" className="error-text">{explain(process.error)}</p>}
    <details className="agent-detail"><summary>已声明能力</summary><dl className="agent-facts">
      {Object.entries(provider.capabilities).map(([name, available]) => <div key={name}><dt>{capabilityLabels[name] ?? name}</dt><dd>{available ? '支持' : '不可用'}</dd></div>)}
      {!Object.keys(provider.capabilities).length && <div><dt>能力</dt><dd>未声明</dd></div>}
    </dl></details>
  </section>
}

function DefaultProvider({ project, providers }: { project?: string; providers: Provider[] }) {
  const key = preferenceKey(project)
  const client = useQueryClient()
  const preferences = useQuery({ queryKey: key, queryFn: ({ signal }) => agent.preferences(project, signal), retry: false })
  const [draft, setDraft] = useState<string>()
  const save = useMutation({ mutationFn: (id: string | null) => agent.savePreferences(project, id), onSuccess: result => {
    void client.invalidateQueries({ queryKey: ['agent', 'preferences'] })
    void client.invalidateQueries({ predicate: ({ queryKey: [feature, pid, row] }) =>
      feature === 'workflows' && (!project || pid === project) && (row === 'registry' || row === 'templates') })
    client.setQueryData(key, result)
    setDraft(undefined)
  } })
  const effective = preferences.data?.effectiveDefaultProvider
  return <form className="agent-settings-stack" onSubmit={event => { event.preventDefault(); if (draft !== undefined) save.mutate(draft || null) }}>
    {preferences.data ? <>
      <label className="agent-setting-field">默认 Agent<select aria-label="默认 Agent" value={draft ?? preferences.data.defaultProvider ?? ''} onChange={event => setDraft(event.target.value)}>
        <option value="">{project ? '继承全局默认' : '使用内置默认'}</option>
        {providers.map(provider => <option key={provider.id} value={provider.id}>{providerName(provider.id)}{provider.available ? '' : '（当前不可用）'}</option>)}
      </select></label>
      <p className="muted">当前有效：{effective ? providerName(effective) : '未设置'}{effective && !providers.some(p => p.id === effective && p.available) && '（不可用）'}</p>
      <div className="agent-toolbar"><button type="submit" disabled={draft === undefined || save.isPending}>保存默认 Agent</button>
        <button type="button" disabled={!preferences.data.defaultProvider || save.isPending} onClick={() => save.mutate(null)}>恢复默认 Agent</button></div>
    </> : preferences.isError ? <p role="alert" className="error-text">{explain(preferences.error)}</p> : <p role="status">正在读取默认 Agent…</p>}
    {save.isError && <p role="alert" className="error-text">{explain(save.error)}</p>}
  </form>
}

export function AgentSettings({ project }: { project?: string }) {
  const list = useQuery({ queryKey: providersKey, queryFn: ({ signal }) => agent.providers(signal), retry: false })
  const [selected, setSelected] = useState('')
  const [scope, setScope] = useState<'global' | 'project'>('global')
  const provider = list.data?.find(item => item.id === selected) ?? list.data?.[0]
  return <div className="agent-settings-stack">
    {list.isPending && <p role="status">正在读取 Agent 安装状态…</p>}
    {list.isError && <p role="alert" className="error-text">{explain(list.error)} <button type="button" onClick={() => void list.refetch()}>重新检查</button></p>}
    {list.data && !provider && <p>没有已注册的 Agent。</p>}
    {provider && <>
      <label className="agent-setting-field"><span><Bot size={15} /> Agent 适配器</span><select value={provider.id} onChange={event => setSelected(event.target.value)}>
        {list.data?.map(item => <option key={item.id} value={item.id}>{providerName(item.id)}</option>)}
      </select></label>
      <Installation key={provider.id} provider={provider} />
      <div className="agent-toolbar" role="group" aria-label="配置范围">
        <button type="button" aria-pressed={scope === 'global'} onClick={() => setScope('global')}>全局</button>
        <button type="button" aria-pressed={scope === 'project'} disabled={!project} onClick={() => setScope('project')}>当前项目</button>
      </div>
      <DefaultProvider key={scope} project={scope === 'project' ? project : undefined} providers={list.data ?? []} />
      <ConfigEditor key={`${provider.id}:${scope}:${project}`} project={project} target={provider.id} scope={scope} provider={provider} />
    </>}
  </div>
}
