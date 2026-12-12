import { useQuery } from '@tanstack/react-query'
import { explain } from '../../shared/api'
import { agent, configKey, providerName } from '../agent/api'
import type { Value, Values } from '../agent/api'
import { ConfigField, isModelField } from '../agent/Settings'
import { roleProvidersQuery } from './RoleSelector'
import { setConfigValue } from './model'

const sourceLabels: Record<string, string> = { project: '项目', global: '全局', default: '默认', native: '原生默认' }

export function ProviderSelect({ label, value, change, empty }: { label: string; value: string; change: (value: string) => void; empty: string }) {
  const query = useQuery(roleProvidersQuery())
  return <label className="role-field">{label}<select value={value} onChange={event => change(event.target.value)} aria-label={label}>
    <option value="">{empty}</option>
    {value && !query.data?.some(provider => provider.id === value) && <option value={value}>{providerName(value)} · {query.data ? '未知' : '尚未验证'}</option>}
    {query.data?.map(provider => <option key={provider.id} value={provider.id}>
      {providerName(provider.id)}{(!provider.available || !provider.adapterAvailable) ? ' · 不可用' : ''}
    </option>)}
  </select>{query.isError && <small className="error-text" role="alert">{explain(query.error)}</small>}</label>
}

export function RoleProviderFields({ providerId, values, onChange, inherited, projectId }: {
  providerId?: string | null; values: Values; onChange: (values: Values) => void; inherited?: Values; projectId?: string
}) {
  const providers = useQuery(roleProvidersQuery())
  const provider = providers.data?.find(item => item.id === providerId)
  const scope = projectId ? 'project' : 'global'
  const config = useQuery({ queryKey: configKey(projectId, providerId ?? '', scope),
    queryFn: ({ signal }) => agent.config(projectId, providerId!, scope, signal), enabled: Boolean(provider), retry: false })
  const available = Boolean(projectId && provider?.available && provider.adapterAvailable)
  const models = useQuery({ queryKey: ['agent', projectId, 'models', providerId, null],
    queryFn: ({ signal }) => agent.models(projectId!, providerId!, undefined, signal), enabled: false, retry: false })
  const fields = config.data?.fields ?? provider?.fields ?? []
  const defaults = config.data?.effective
  const modelField = fields.find(isModelField)
  const currentModel = modelField && (values[modelField.id] ?? inherited?.[modelField.id] ?? defaults?.[modelField.id] ?? modelField.default ?? undefined)
  const model = typeof currentModel === 'string' ? currentModel : undefined
  const stale = Object.entries(values).filter(([id]) => !fields.some(field => field.id === id))
  function change(id: string, value?: Value) { onChange(setConfigValue(values, id, value)) }

  return <div className="role-stack">
    {provider && (!provider.available || !provider.adapterAvailable) && <p className="role-warning">{providerName(provider.id)} 不可用</p>}
    {config.isError && <p className="role-warning">配置来源无法读取：{explain(config.error)}</p>}
    {available && provider?.capabilities.modelSelection && <div className="role-inline"><button type="button" className="compact-button" disabled={models.isFetching} onClick={() => void models.refetch()}>
      {models.isFetching ? '正在查询模型…' : '查询可用模型'}</button>{models.isError && <small className="role-warning">{explain(models.error)}</small>}</div>}
    {fields.length > 0 && <div className="role-grid">{fields.map(field => {
      const explicit = Object.hasOwn(values, field.id)
      const inheritedValue = inherited?.[field.id]
      const fallback = inheritedValue ?? defaults?.[field.id] ?? field.default
      const source = config.data?.sources[field.id]
      const label = inheritedValue != null ? '角色' : source ? sourceLabels[source] ?? source : fallback != null ? '默认' : undefined
      return <div className="role-field" key={field.id}>
        <span className="role-inline">{field.label}{!explicit && label && <small className="muted">{label}</small>}</span>
        <ConfigField field={field} value={values[field.id] ?? fallback ?? undefined} models={models.data?.models} model={model} change={value => change(field.id, value)} />
        {explicit && <div><button type="button" className="compact-button" onClick={() => change(field.id)}>恢复继承</button></div>}
        {field.description && <small className="muted">{field.description}</small>}
      </div>
    })}</div>}
    {stale.length > 0 && (provider || !providers.isPending) && <section className="role-issues role-warning"><strong>当前 Provider 未声明的配置项</strong>
      <ul className="role-stack">{stale.map(([id]) => <li key={id}>{id} <button type="button" className="compact-button" onClick={() => change(id)}>移除此配置</button></li>)}</ul></section>}
  </div>
}
