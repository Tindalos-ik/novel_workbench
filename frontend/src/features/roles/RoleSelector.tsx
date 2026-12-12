import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Bot } from 'lucide-react'
import { explain } from '../../shared/api'
import { agent, providerName, providersKey } from '../agent/api'
import type { Provider, Values } from '../agent/api'
import { isEffortField, isModelField } from '../agent/Settings'
import { rolesQueryOptions } from './api'
import type { Role, RoleDraft } from './api'
import { filterRoles } from './model'
import './roles.css'

export const roleProvidersQuery = () => ({ queryKey: providersKey, queryFn: ({ signal }: { signal: AbortSignal }) => agent.providers(signal), retry: false })

export function RoleIcon({ role }: { role: RoleDraft }) {
  const color = /^#[\da-f]{6}$/i.test(role.color) ? role.color : undefined
  return <span className="role-icon" aria-hidden="true" style={color ? { color } : undefined}>{role.icon || <Bot size={19} />}</span>
}

export function roleModelInfo(config: Values, provider?: Provider) {
  const keys = Object.keys(config)
  const model = provider?.fields.find(isModelField)?.id ?? keys.find(id => /^(model|model[_-]?id)$/i.test(id))
  const effort = provider?.fields.find(isEffortField)?.id ?? keys.find(id => /^(?:effort|thought_level|thinking|(?:thinking|reasoning)[_-]?(?:level|effort))$/i.test(id))
  return { model: model ? config[model] : undefined, effort: effort ? config[effort] : undefined }
}

export function RoleSummary({ role, provider }: { role: RoleDraft; provider?: Provider }) {
  const { model, effort } = roleModelInfo(role.config, provider)
  return <span className="role-summary">{role.provider ? providerName(role.provider) : '运行时选 Provider'} · {model === undefined && effort === undefined
    ? '继承模型与思考强度' : `${model ?? '继承模型'} · ${effort === undefined ? '继承思考强度' : `思考强度 ${effort}`}`} · {role.skills.length} 个 Skill</span>
}

export function roleUnavailable(role: RoleDraft, providers?: Provider[]): string | undefined {
  if (!role.enabled) return '已禁用'
  if (!role.provider || !providers) return
  const provider = providers.find(item => item.id === role.provider)
  if (!provider || !provider.available || !provider.adapterAvailable) return '默认 Provider 不可用，请覆盖'
}

type Props = { value: string; onChange: (id: string) => void; roles?: Role[]; projectId?: string; disabled?: boolean }
export function RoleSelector({ value, onChange, roles: supplied, disabled }: Props) {
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('')
  const roles = useQuery({ ...rolesQueryOptions(), enabled: supplied === undefined })
  const providers = useQuery(roleProvidersQuery())
  const items = supplied ?? roles.data ?? []
  const matches = filterRoles(items, search, category)
  const selected = items.find(role => role.id === value)
  const categories = [...new Set(items.map(role => role.category).filter(Boolean))].sort()
  const listed = !value || matches.some(role => role.id === value)
  const warning = selected && roleUnavailable(selected, providers.data)
  return <fieldset className="role-embedded role-stack" disabled={disabled}>
    <legend>Agent 角色</legend>
    <div className="role-inline">
      <input type="search" aria-label="搜索可选角色" placeholder="搜索名称、简介或标签" value={search} onChange={event => setSearch(event.target.value)} />
      <select aria-label="可选角色分类" value={category} onChange={event => setCategory(event.target.value)}>
        <option value="">全部分类</option>{categories.map(item => <option key={item}>{item}</option>)}
      </select>
    </div>
    <select aria-label="选择角色" value={value} onChange={event => onChange(event.target.value)}>
      <option value="">请选择角色</option>
      {!listed && <option value={value} disabled>{selected?.name ?? `角色不存在或不可见（${value}）`}</option>}
      {matches.map(role => {
        const unavailable = roleUnavailable(role, providers.data)
        return <option key={role.id} value={role.id} disabled={!role.enabled}>
          {role.icon ? `${role.icon} ` : ''}{role.name}{role.category && ` · ${role.category}`} · {role.provider ? providerName(role.provider) : '未指定 Provider'}{unavailable && ` · ${unavailable}`}
        </option>
      })}
    </select>
    {supplied === undefined && roles.isError && <p role="alert" className="error-text">{explain(roles.error)} <button type="button" onClick={() => void roles.refetch()}>重试</button></p>}
    {supplied === undefined && roles.isPending && <p role="status">正在读取角色…</p>}
    {!roles.isError && (supplied !== undefined || roles.isSuccess) && !matches.length && <small className="muted">没有匹配的角色。</small>}
    {selected && <div className="role-identity"><RoleIcon role={selected} /><div><strong>{selected.name}</strong>
      {selected.description && <p>{selected.description}</p>}
      <RoleSummary role={selected} provider={providers.data?.find(provider => provider.id === selected.provider)} />
      {(warning || !selected.provider) && <p className="role-warning">{warning ?? '请先选择 Provider。'}</p>}
    </div></div>}
  </fieldset>
}
