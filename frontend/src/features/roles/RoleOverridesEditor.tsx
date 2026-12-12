import type { RoleDraft, RoleFormat, RoleOverrides } from './api'
import { ProviderSelect, RoleProviderFields } from './RoleProviderFields'
import { RoleResourceContext } from './RoleResources'
import { RoleSkillPicker } from './RoleSkillPicker'
import { formats } from './model'
import './roles.css'

type Props = { role: RoleDraft; value: RoleOverrides; onChange: (value: RoleOverrides) => void; projectId?: string; resourceSelectors?: boolean }
const own = Object.hasOwn

export function RoleOverridesEditor({ role, value, onChange, projectId, resourceSelectors = true }: Props) {
  const provider = value.provider ?? role.provider
  const inherited = provider === role.provider ? role.config : undefined
  const hasTimeout = own(value, 'timeout') && value.timeout !== undefined
  const mode = !hasTimeout ? 'inherit' : value.timeout === null ? 'clear' : 'custom'
  function change<Key extends keyof RoleOverrides>(name: Key, next: RoleOverrides[Key]) {
    const result = { ...value }
    if (next === undefined) delete result[name]
    else result[name] = next
    onChange(result)
  }
  return <fieldset className="role-embedded role-stack">
    <legend>本次覆盖</legend>
    <ProviderSelect label="覆盖 Provider" value={value.provider ?? ''} empty={role.provider ? '继承角色 Provider' : '请选择 Provider'} change={next => change('provider', next || undefined)} />
    <RoleProviderFields providerId={provider} values={value.config ?? {}} inherited={inherited} projectId={projectId} onChange={next => change('config', Object.keys(next).length ? next : undefined)} />
    <div className="role-grid">
      <label className="role-field">输出格式覆盖<select value={value.format === undefined ? 'inherit' : value.format ?? 'clear'} onChange={event => {
        const choice = event.target.value
        change('format', choice === 'inherit' ? undefined : choice === 'clear' ? null : choice as RoleFormat)
      }}><option value="inherit">继承{role.format ? `（${formats[role.format]}）` : ''}</option><option value="clear">不指定格式</option>
        {Object.entries(formats).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label className="role-field">超时覆盖<select value={mode} onChange={event => {
        change('timeout', event.target.value === 'inherit' ? undefined : event.target.value === 'clear' ? null : role.timeout ?? 600)
      }}><option value="inherit">继承{role.timeout === null ? '' : `（${role.timeout} 秒）`}</option><option value="clear">不指定超时</option>
        <option value="custom">自定义</option></select></label>
      {mode === 'custom' && <label className="role-field">超时覆盖（秒）<input type="number" min={1} max={86400} step={1} value={value.timeout ?? ''}
        onChange={event => { if (Number.isInteger(event.target.valueAsNumber)) change('timeout', event.target.valueAsNumber) }} /></label>}
    </div>
    <details open={(value.addSkills?.length ?? 0) > 0 || (value.removeSkills?.length ?? 0) > 0 || undefined}>
      <summary>本次 Skills 调整</summary>
      {role.skills.length > 0 && <div className="role-stack">
        {role.skills.map(id => <label key={id} className="role-check"><input type="checkbox" checked={value.removeSkills?.includes(id) ?? false} onChange={event => {
          const previous = value.removeSkills ?? []
          const next = event.target.checked ? [...previous, id] : previous.filter(entry => entry !== id)
          change('removeSkills', next.length ? next : undefined)
        }} />本次不使用 {id}</label>)}</div>}
      {value.removeSkills?.filter(id => !role.skills.includes(id)).map(id => <p key={id} className="role-warning">原绑定 {id} 已不存在。
        <button type="button" className="compact-button" onClick={() => {
          const next = value.removeSkills?.filter(entry => entry !== id); change('removeSkills', next?.length ? next : undefined)
        }}>移除此覆盖</button></p>)}
      <RoleSkillPicker value={value.addSkills ?? []} onChange={skills => change('addSkills', skills.length ? skills : undefined)}
        exclude={role.skills} provider={provider} label="本次追加 Skills" />
    </details>
    {resourceSelectors && <RoleResourceContext projectId={projectId} chapter={value.chapter} volume={value.volume} entries={value.resourceRefs}
      onChapter={chapter => change('chapter', chapter)} onVolume={volume => change('volume', volume)} onEntries={refs => change('resourceRefs', refs)} />}
    {Object.values(value).some(item => item !== undefined) && <div><button type="button" className="compact-button" onClick={() => onChange({})}>{resourceSelectors ? '清除所有覆盖' : '清除运行覆盖'}</button></div>}
  </fieldset>
}
