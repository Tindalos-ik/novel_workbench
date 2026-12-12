import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowDown, ArrowUp } from 'lucide-react'
import { explain } from '../../shared/api'
import { roleSkillsQueryOptions } from './api'
import { moveSkill } from './model'

export function RoleSkillPicker({ value, onChange, provider, onOpenSkill, exclude, label = '绑定的 Skills', ordered = false }: {
  value: string[]; onChange: (value: string[]) => void; provider?: string | null; onOpenSkill?: (id: string) => void
  exclude?: string[]; label?: string; ordered?: boolean
}) {
  const [search, setSearch] = useState('')
  const skills = useQuery(roleSkillsQueryOptions())
  const known = skills.data
  const term = search.trim().toLowerCase()
  const matches = known?.filter(skill => !value.includes(skill.id) && !exclude?.includes(skill.id) &&
    (skill.name.toLowerCase().includes(term) || skill.id.toLowerCase().includes(term)))
  return <section className="role-stack" aria-label={label}>
    {provider && provider !== 'agy' && <p className="role-warning">当前 Provider 不传递工作台 Skill。</p>}
    {!provider && value.length > 0 && <small className="muted">兼容性待检查</small>}
    <ol className="role-items">{value.map((id, index) => {
      const skill = known?.find(entry => entry.id === id)
      return <li key={id}><span>{skill?.name ?? id}{known && !skill && ' · 未找到'}{skill?.readable === false ? ' · 不可读取' : skill && !skill.enabled && ' · 已停用'}</span>
        <div className="role-inline">
          {skill && onOpenSkill && <button type="button" className="compact-button" aria-label={`查看 Skill ${id}`} onClick={() => onOpenSkill(id)}>查看</button>}
          {ordered && <>
            <button type="button" className="icon-button" disabled={index === 0} aria-label={`上移 Skill ${id}`} onClick={() => onChange(moveSkill(value, index, -1))}><ArrowUp size={16} /></button>
            <button type="button" className="icon-button" disabled={index + 1 === value.length} aria-label={`下移 Skill ${id}`} onClick={() => onChange(moveSkill(value, index, 1))}><ArrowDown size={16} /></button>
          </>}
          <button type="button" className="compact-button" aria-label={`移除 Skill ${id}`} onClick={() => onChange(value.filter(other => other !== id))}>移除</button>
        </div>
      </li>
    })}</ol>
    <input type="search" aria-label="搜索 Skill" placeholder="搜索工作台 Skill" value={search} onChange={event => setSearch(event.target.value)} />
    {skills.isPending && <p role="status">正在读取工作台 Skills…</p>}
    {skills.isError && <p className="error-text" role="alert">{explain(skills.error)} <button type="button" onClick={() => void skills.refetch()}>重试</button></p>}
    {matches && (matches.length === 0 ? <small className="muted">没有可添加的 Skill。</small> : <ul className="role-items role-search-results">
      {matches.map(skill => <li key={skill.id}><span>{skill.name}{skill.readable === false ? ' · 不可读取' : !skill.enabled && ' · 已停用'}</span>
        <div className="role-inline">
          {onOpenSkill && skill.readable !== false && <button type="button" className="compact-button" aria-label={`查看 Skill ${skill.id}`} onClick={() => onOpenSkill(skill.id)}>查看</button>}
          <button type="button" className="compact-button" aria-label={`添加 Skill ${skill.name}`} disabled={!skill.enabled || value.length >= 32} onClick={() => onChange([...value, skill.id])}>添加</button>
        </div>
      </li>)}
    </ul>)}
  </section>
}
