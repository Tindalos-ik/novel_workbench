import { useState, type ReactNode } from 'react'
import type { ModuleProps, Resource } from '../../shared/workbench'
import { BadgeCheck, Clipboard, Pencil } from 'lucide-react'
import { explain } from '../../shared/api'
import {
  asOptions, chapterOptions, FormDialog, ReferenceList, ReferencesField, ResourceLink, SelectField,
  statusOptions, TextField, TextList,
} from './controls'
import { chapterFields, editPatch, ids, orderResources, reference, relationships, statuses, statusOf, text } from './model'

type DetailProps = ModuleProps & { resource: Resource }

const dateTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const formatDate = (value: string) => dateTime.format(new Date(value))

function Property({ label, children }: { label: string; children: ReactNode }) {
  return <div><dt>{label}</dt><dd>{children || <span className="library-muted">未填写</span>}</dd></div>
}

export function Details(props: DetailProps) {
  const { collection, open, resource, resources, update } = props
  const { kind, id, parent_id: parent } = resource
  const [original, setOriginal] = useState<Resource | null>(null)
  const [notice, setNotice] = useState<{ error?: boolean; text: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const timeline = kind === 'event' ? resources.timelines.find(record => record.id === parent) : undefined
  const current = timeline && reference(timeline, 'current_event_id') === id
  const timelineEvents = kind === 'timeline' ? resources.timelines.filter(record => record.parent_id === id).sort(orderResources) : []

  async function changeCurrent() {
    if (!timeline) return
    setBusy(true)
    setNotice(null)
    try {
      await update('timelines', timeline.id, { meta: { ...timeline.meta, current_event_id: current ? null : id } })
      setNotice({ text: current ? '已取消当前剧情时间标记。' : '已设为当前剧情时间。' })
    } catch (failure) {
      setNotice({ error: true, text: explain(failure) })
    } finally {
      setBusy(false)
    }
  }

  async function copyCorpus() {
    try {
      await navigator.clipboard.writeText(resource.body)
      setNotice({ text: '已复制正文。' })
    } catch {
      setNotice({ error: true, text: '无法访问剪贴板，请在编辑器中手动复制正文。' })
    }
  }

  return <section className="library-details" aria-label="资料详情">
    <div className="library-actions">
      <button type="button" onClick={() => { setNotice(null); setOriginal(resource) }}><Pencil aria-hidden="true" />编辑属性</button>
      {kind === 'corpus' && <button type="button" onClick={() => void copyCorpus()} title="复制已保存的正文">
        <Clipboard aria-hidden="true" />复制正文</button>}
      {timeline && <button type="button" disabled={busy} onClick={() => void changeCurrent()}>
        <BadgeCheck aria-hidden="true" />{current ? '取消当前剧情时间' : '设为当前剧情时间'}
      </button>}
    </div>
    {notice && <p className={notice.error ? 'library-error' : 'library-feedback'} role={notice.error ? 'alert' : 'status'}>{notice.text}</p>}
    <dl className="library-properties">
      <Property label="标题">{resource.title}</Property>
      <Property label="标签">{resource.tags.length > 0 && <ul className="library-tags">
        {resource.tags.map(tag => <li className="library-badge" key={tag}>{tag}</li>)}
      </ul>}</Property>
      {(kind === 'worldbuilding' || kind === 'corpus' || kind === 'category') && <Property label="所属分类">
        {parent ? <ResourceLink collection={collection} id={parent} resources={resources[collection]} open={open} /> : '根目录'}
      </Property>}
      {kind === 'character' && <>
        <Property label="别名">{ids(resource, 'aliases').join('、')}</Property>
        <Property label="身份">{text(resource, 'identity')}</Property>
        <Property label="所属势力">{text(resource, 'faction')}</Property>
        <Property label="简介">{text(resource, 'summary')}</Property>
        <Property label="人物关系">{relationships(resource).length > 0 && <ul className="library-relationships">
          {relationships(resource).map(({ character_id, type, description }, index) => <li key={index}>
            <ResourceLink collection="characters" id={character_id} resources={resources.characters} open={open} />
            <span className="library-badge">{type}</span>
            {description && <p>{description}</p>}
          </li>)}
        </ul>}</Property>
      </>}
      {kind === 'timeline' && <>
        <Property label="当前剧情时间">
          <ResourceLink collection="timelines" id={reference(resource, 'current_event_id')} resources={timelineEvents} open={open} />
        </Property>
        <Property label="事件顺序"><ReferenceList collection="timelines" value={timelineEvents.map(record => record.id)} resources={timelineEvents} open={open} /></Property>
      </>}
      {kind === 'event' && <>
        <Property label="所属时间线"><ResourceLink collection="timelines" id={parent} resources={resources.timelines} open={open} /></Property>
        <Property label="时间描述">{text(resource, 'time')} {current && <span className="library-badge">当前剧情时间</span>}</Property>
        <Property label="排序值">{String(resource.order)}</Property>
        <Property label="地点">{text(resource, 'location')}</Property>
        <Property label="参与人物"><ReferenceList collection="characters" value={ids(resource, 'character_ids')} resources={resources.characters} open={open} /></Property>
        <Property label="关联章节"><ReferenceList collection="chapters" value={ids(resource, 'chapter_ids')} resources={resources.chapters} open={open} /></Property>
      </>}
      {kind === 'foreshadowing' && <>
        <Property label="状态"><span className="library-badge" data-status={statusOf(resource)}>{statuses[statusOf(resource)]}</span></Property>
        <Property label="埋设位置">{text(resource, 'setup_location')}</Property>
        <Property label="回收计划">{text(resource, 'payoff_plan')}</Property>
        {Object.entries(chapterFields).map(([key, label]) => <Property key={key} label={label}>
          <ResourceLink collection="chapters" id={reference(resource, key)} resources={resources.chapters} open={open} />
        </Property>)}
        <Property label="关联人物"><ReferenceList collection="characters" value={ids(resource, 'character_ids')} resources={resources.characters} open={open} /></Property>
        <Property label="备注">{text(resource, 'notes')}</Property>
      </>}
      {kind === 'corpus' && <>
        <Property label="来源">{text(resource, 'source')}</Property>
        <Property label="备注">{text(resource, 'notes')}</Property>
        <Property label="创建时间"><time dateTime={resource.created_at}>{formatDate(resource.created_at)}</time></Property>
        <Property label="更新时间"><time dateTime={resource.updated_at}>{formatDate(resource.updated_at)}</time></Property>
      </>}
    </dl>
    {original && <EditDetails {...props} original={original} cancel={() => setOriginal(null)} saved={changed => {
      setOriginal(null)
      if (changed) setNotice({ text: '属性已保存。' })
    }} />}
  </section>
}

function EditDetails({ cancel, collection, original, resource, resources, saved, update }: DetailProps & {
  original: Resource; cancel: () => void; saved: (changed: boolean) => void
}) {
  const [draft, setDraft] = useState(original)
  const [order, setOrder] = useState(String(original.order))
  const { kind } = draft
  const people = kind === 'character' || kind === 'event' || kind === 'foreshadowing' ? asOptions(resources.characters.filter(record => record.id !== draft.id)) : []
  const chapters = kind === 'event' || kind === 'foreshadowing' ? chapterOptions(resources.chapters, resources.volumes) : []

  function setMeta(key: string, value: unknown) {
    setDraft(previous => ({ ...previous, meta: { ...previous.meta, [key]: value } }))
  }

  async function save() {
    const title = draft.title.trim()
    if (!title) throw new Error('标题不能为空。')
    const changes = { ...draft, title }
    if (kind === 'event') {
      changes.order = Number(order)
      if (!order.trim() || !Number.isFinite(changes.order)) throw new Error('请输入有效的排序值。')
    } else if (kind === 'character') {
      const outgoing = relationships(draft)
      if (outgoing.some(relation => !relation.character_id || !relation.type.trim())) throw new Error('每条关系均需指定关联人物和类型。')
      if (outgoing.length) changes.meta = { ...draft.meta, relationships: outgoing.map(relation => ({ ...relation, type: relation.type.trim() })) }
    }
    const patch = editPatch(original, changes, resource)
    const changed = Object.keys(patch).length > 0
    if (changed) await update(collection, resource.id, patch)
    saved(changed)
  }

  return <FormDialog title="编辑属性" cancel={cancel} submit={save}>
    <TextField label="标题" value={draft.title} set={title => setDraft(previous => ({ ...previous, title }))} required />
    <TextList label="标签" initial={original.tags} set={tags => setDraft(previous => ({ ...previous, tags }))} />
    {kind === 'character' && <>
      <TextList label="别名" initial={ids(original, 'aliases')} set={value => setMeta('aliases', value)} />
      <TextField label="身份" value={text(draft, 'identity')} set={value => setMeta('identity', value)} />
      <TextField label="所属势力" value={text(draft, 'faction')} set={value => setMeta('faction', value)} />
      <TextField label="简介" value={text(draft, 'summary')} set={value => setMeta('summary', value)} multiline />
      <fieldset className="library-group">
        <legend>人物关系</legend>
        {relationships(draft).map((relation, index, all) => {
          function change(patch: Partial<typeof relation>) {
            setMeta('relationships', all.map((item, itemIndex) => itemIndex === index ? { ...item, ...patch } : item))
          }
          return <fieldset className="library-group" key={index}>
            <legend>关系 {index + 1}</legend>
            <SelectField label="关联人物" value={relation.character_id} options={people} empty="选择人物" set={character_id => change({ character_id })} required />
            <TextField label="关系类型" value={relation.type} set={type => change({ type })} required />
            <TextField label="关系描述" value={relation.description} set={description => change({ description })} multiline />
            <button type="button" className="library-danger" onClick={() => setMeta('relationships', all.filter((_, itemIndex) => itemIndex !== index))}>删除关系</button>
          </fieldset>
        })}
        <button type="button" disabled={!people.length} onClick={() => setMeta('relationships', [...relationships(draft), { character_id: '', type: '', description: '' }])}>添加关系</button>
        {!people.length && <span className="library-muted">请先创建其他人物。</span>}
      </fieldset>
    </>}
    {kind === 'timeline' && <SelectField label="当前剧情时间" value={reference(draft, 'current_event_id') ?? ''} empty="未设置"
      options={asOptions(resources.timelines.filter(record => record.parent_id === draft.id).sort(orderResources))}
      set={value => setMeta('current_event_id', value || null)} />}
    {kind === 'event' && <>
      <TextField label="时间描述" value={text(draft, 'time')} set={value => setMeta('time', value)} />
      <div className="library-field">
        <label className="library-field">排序值
          <input type="number" step="any" value={order} onChange={event => setOrder(event.target.value)} required aria-describedby="library-order-hint" />
        </label>
        <span className="library-muted" id="library-order-hint">从小到大排列，与时间描述无关。</span>
      </div>
      <TextField label="地点" value={text(draft, 'location')} set={value => setMeta('location', value)} />
      <ReferencesField label="参与人物" value={ids(draft, 'character_ids')} options={people} set={value => setMeta('character_ids', value)} />
      <ReferencesField label="关联章节" value={ids(draft, 'chapter_ids')} options={chapters} set={value => setMeta('chapter_ids', value)} />
    </>}
    {kind === 'foreshadowing' && <>
      <SelectField label="状态" value={statusOf(draft)} empty="选择状态" options={statusOptions} set={value => setMeta('status', value)} required />
      <TextField label="埋设位置" value={text(draft, 'setup_location')} set={value => setMeta('setup_location', value)} multiline />
      <TextField label="回收计划" value={text(draft, 'payoff_plan')} set={value => setMeta('payoff_plan', value)} multiline />
      {Object.entries(chapterFields).map(([key, label]) => <SelectField key={key} label={label} value={reference(draft, key) ?? ''}
        options={chapters} empty="未关联" set={value => setMeta(key, value || null)} />)}
      <ReferencesField label="关联人物" value={ids(draft, 'character_ids')} options={people} set={value => setMeta('character_ids', value)} />
      <TextField label="备注" value={text(draft, 'notes')} set={value => setMeta('notes', value)} multiline />
    </>}
    {kind === 'corpus' && <>
      <TextField label="来源" value={text(draft, 'source')} set={value => setMeta('source', value)} />
      <TextField label="备注" value={text(draft, 'notes')} set={value => setMeta('notes', value)} multiline />
    </>}
  </FormDialog>
}
