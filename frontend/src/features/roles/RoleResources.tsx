import { useState } from 'react'
import type { Collection } from '../../shared/workbench'
import type { AgentResource, ResourceRef } from '../agent/api'
import { ResourcePicker } from '../agent/Composer'
import type { ResourceRule, RuleSelector } from './api'
import { collectionNames, refKey, resourceCollections } from './model'

function RoleResourcePicker({ project, fixed, choose, close, exclude }: {
  project: string; fixed?: Collection; choose: (entry: AgentResource) => void; close: () => void; exclude?: ResourceRef[]
}) {
  const [term, setTerm] = useState('')
  const [collection, setCollection] = useState<Collection | ''>(fixed ?? '')
  return <ResourcePicker project={project} collection={collection} setCollection={setCollection} term={term} setTerm={setTerm} close={close}
    collections={fixed ? [[fixed, collectionNames[fixed]]] : resourceCollections} showPaths={false}
    disabled={entry => exclude?.some(ref => refKey(ref) === refKey(entry)) ?? false} choose={choose} />
}

export function RoleResourceContext({ projectId, chapter, volume, entries, onChapter, onVolume, onEntries }: {
  projectId?: string; chapter?: ResourceRef; volume?: ResourceRef; entries?: ResourceRef[]
  onChapter: (value?: ResourceRef) => void; onVolume: (value?: ResourceRef) => void; onEntries: (value?: ResourceRef[]) => void
}) {
  const [picker, setPicker] = useState<'chapters' | 'volumes' | 'refs'>()
  const [titles, setTitles] = useState<Record<string, string>>({})
  return <section className="role-stack" aria-label="任务小说资源">
    <div className="role-inline">
      <button type="button" className="compact-button" disabled={!projectId} onClick={() => setPicker('chapters')}>选择当前章节</button>
      {chapter && <><span>章节 · {titles[`${projectId}:${refKey(chapter)}`] ?? chapter.id}</span><button type="button" className="compact-button" onClick={() => onChapter()}>清除章节</button></>}
    </div>
    <div className="role-inline">
      <button type="button" className="compact-button" disabled={!projectId} onClick={() => setPicker('volumes')}>选择当前分卷</button>
      {volume && <><span>分卷 · {titles[`${projectId}:${refKey(volume)}`] ?? volume.id}</span><button type="button" className="compact-button" onClick={() => onVolume()}>清除分卷</button></>}
    </div>
    {!projectId && <small className="muted">请先打开小说项目。</small>}
    <div className="role-inline"><button type="button" className="compact-button" disabled={!projectId || (entries?.length ?? 0) >= 64} onClick={() => setPicker('refs')}>添加小说资源</button></div>
    {entries?.length ? <ul className="role-items">{entries.map(entry => <li key={refKey(entry)}>
      <span>{collectionNames[entry.collection]} · {titles[`${projectId}:${refKey(entry)}`] ?? entry.id}</span><button type="button" className="compact-button" aria-label={`移除资源 ${entry.id}`} onClick={() => {
        const next = entries.filter(other => refKey(other) !== refKey(entry)); onEntries(next.length ? next : undefined)
      }}>移除</button>
    </li>)}</ul> : null}
    {projectId && picker && <RoleResourcePicker key={`${projectId}:${picker}`} project={projectId} fixed={picker === 'refs' ? undefined : picker} exclude={picker === 'refs' ? entries : undefined}
      close={() => setPicker(undefined)} choose={({ collection, id, title }) => {
        const ref = { collection, id }
        setTitles(previous => ({ ...previous, [`${projectId}:${refKey(ref)}`]: title }))
        if (picker === 'chapters') onChapter(ref)
        else if (picker === 'volumes') onVolume(ref)
        else onEntries([...(entries ?? []), ref])
        setPicker(undefined)
      }} />}
  </section>
}

const selectors: Record<RuleSelector, string> = {
  total_outline: '小说总纲', volume_outline: '当前分卷大纲', chapter_outline: '当前章节细纲', chapter: '当前章节正文',
  previous_chapters: '前若干章', worldbuilding: '世界观资源', task_references: '任务引用资源',
}
export function RoleResourceRuleEditor({ value, onChange }: { value: ResourceRule[]; onChange: (value: ResourceRule[]) => void }) {
  function update(index: number, rule: ResourceRule) { onChange(value.map((previous, i) => index === i ? rule : previous)) }
  return <div className="role-stack">
    <p className="muted">缺少必要资源时无法运行。</p>
    {value.map((rule, index) => <fieldset className="role-embedded role-stack" key={index}>
      <legend>规则 {index + 1}</legend><div className="role-grid">
        <label className="role-field">资源规则类型<select value={rule.selector} onChange={event => {
          const selector = event.target.value as RuleSelector
          update(index, { selector, required: rule.required, delivery: rule.delivery })
        }}>{Object.entries(selectors).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
        <label className="role-field">传递方式<select value={rule.delivery ?? 'reference'} onChange={event => update(index, { ...rule, delivery: event.target.value as ResourceRule['delivery'] })}>
          <option value="reference">资源引用</option><option value="excerpt">正文摘录</option></select></label>
        {rule.selector === 'previous_chapters' && <label className="role-field">前置章节数<input type="number" min={1} max={50} step={1} placeholder="留空时默认 1 章" value={rule.count ?? ''}
          onChange={event => update(index, { ...rule, count: event.target.value === '' ? undefined : event.target.valueAsNumber })} /></label>}
        {rule.selector === 'worldbuilding' && <label className="role-field">世界观类型<input placeholder="不限类型" value={rule.kind ?? ''} onChange={event => update(index, { ...rule, kind: event.target.value || undefined })} /></label>}
        {rule.selector === 'task_references' && <label className="role-field">引用资源分类<select value={rule.collection ?? ''} onChange={event => update(index, { ...rule, collection: (event.target.value || undefined) as Collection | undefined })}>
          <option value="">全部分类</option>{resourceCollections.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select></label>}
      </div><div className="role-inline">
        <label className="role-check"><input type="checkbox" checked={rule.required ?? false} onChange={event => update(index, { ...rule, required: event.target.checked })} />必要资源</label>
        <button className="compact-button" type="button" onClick={() => onChange(value.filter((_, i) => i !== index))}>移除规则 {index + 1}</button>
      </div>
    </fieldset>)}
    <div><button type="button" className="compact-button" disabled={value.length >= 32} onClick={() => onChange([...value, { selector: 'total_outline', required: false, delivery: 'reference' }])}>添加资源规则</button></div>
  </div>
}
