import { useState } from 'react'
import { ArrowRight, Plus } from 'lucide-react'
import { matches, ordered } from '../../shared/resource'
import { ResourceRow, SidebarSearch, useResourceActions } from '../../shared/Sidebar'
import type { ModuleProps, Resource } from '../../shared/workbench'
import { outlineFor, scopeLabels, scopeOf } from './links'
import type { Scope } from './links'

export function OutlinesSidebar(props: ModuleProps) {
  const [search, setSearch] = useState('')
  const [error, setError] = useState('')
  const { resources, active, open } = props
  const { create, actions } = useResourceActions(props, setError)
  const volumes = resources.volumes.slice().sort(ordered)
  const chapters = resources.chapters.slice().sort(ordered)
  const group = (scope: Scope, target: Resource | null) => {
    const outline = outlineFor(resources.outlines, scope, target?.id ?? null)
    const title = target ? target.title : '总纲'
    if (!matches(outline?.title ?? '', search) && !matches(title, search)) return null
    return outline ? <ResourceRow title={outline.title} selected={active?.id === outline.id} open={() => open('outlines', outline.id)} actions={actions('outlines', outline)} />
      : <button type="button" className="tree-add" aria-label={'新建' + scopeLabels[scope] + (target ? '：' + target.title : '')} onClick={() => void create('outlines', scopeLabels[scope], {
        kind: 'outline', title: target ? title + ' · ' + scopeLabels[scope] : title, meta: { scope, target_id: target?.id ?? null },
      })}><Plus size={14} /> {target ? title + ' · ' + scopeLabels[scope] : '新建总纲'}</button>
  }
  return <section className="module-sidebar" aria-label="大纲资源">
    <div className="sidebar-tools"><SidebarSearch value={search} change={setSearch} /></div>
    {error && <p className="sidebar-error error-text" role="alert">{error}</p>}
    <h3 className="group-heading">总纲</h3>{group('book', null)}
    <h3 className="group-heading">分卷大纲</h3>
    {volumes.length ? volumes.map((volume) => <div key={volume.id}>{group('volume', volume)}</div>) : <p className="sidebar-empty">尚未创建分卷。</p>}
    <h3 className="group-heading">章节细纲</h3>
    {!chapters.length && <p className="sidebar-empty">尚未创建章节。</p>}
    {volumes.map((volume) => {
      const rows = chapters.filter((chapter) => chapter.parent_id === volume.id).map((chapter) => ({ chapter, row: group('chapter', chapter) })).filter(({ row }) => row)
      return rows.length > 0 && <details key={volume.id} open><summary>{volume.title}</summary>
        <div className="volume-children">{rows.map(({ chapter, row }) => <div key={chapter.id}>{row}</div>)}</div>
      </details>
    })}
    {chapters.filter((chapter) => !volumes.some((volume) => volume.id === chapter.parent_id)).map((chapter) => <div key={chapter.id}>{group('chapter', chapter)}</div>)}
  </section>
}

export function OutlineDetails({ active, resources, open }: ModuleProps) {
  if (!active) return null
  const scope = scopeOf(active)
  if (scope === 'book') return <div className="document-links muted">整部小说 · 总纲</div>
  const collection = scope === 'volume' ? 'volumes' : 'chapters'
  const target = resources[collection].find((item) => item.id === active.meta.target_id)
  return <div className="document-links">
    {target ? <button type="button" className="compact-button" onClick={() => open(collection, target.id)}>打开{scope === 'volume' ? '分卷' : '章节'}：{target.title} <ArrowRight size={14} /></button>
      : <span className="muted">关联的{scope === 'volume' ? '分卷' : '章节'}暂不可用。</span>}
  </div>
}
