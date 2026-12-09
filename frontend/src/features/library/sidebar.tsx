import { useMemo, useState, type CSSProperties } from 'react'
import type { ModuleProps, Resource } from '../../shared/workbench'
import { explain } from '../../shared/api'
import { ResourceRow, type RowAction } from '../../shared/Sidebar'
import { chapterOptions, FormDialog, SelectField, statusOptions, TextField } from './controls'
import {
  characterBody, editPatch, folderOptions, hasCategories, isFolder, listRows, matches, modules,
  nextOrder, readCorpusFile, reference, statuses, statusOf, text, type Filters, type LibraryCollection,
} from './model'

type LibraryProps = ModuleProps & { collection: LibraryCollection }
type Operation =
  | { mode: 'create'; kind: Resource['kind']; parent: string | null }
  | { mode: 'import'; parent: string | null }
  | { mode: 'rename' | 'move'; resource: Resource }

const emptyFilters: Filters = { query: '', tag: '', timeline: '', status: '', chapter: '' }

export function Sidebar(props: LibraryProps) {
  const { active, collection, open, remove, resources } = props
  const records = resources[collection]
  const module = modules[collection]
  const categories = hasCategories(collection)
  const [filters, setFilters] = useState<Filters>(emptyFilters)
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set())
  const [operation, setOperation] = useState<Operation | null>(null)
  const [feedback, setFeedback] = useState('')
  const [error, setError] = useState('')
  const [deleting, setDeleting] = useState(false)
  const filtering = Boolean(filters.query.trim() || filters.tag || filters.timeline || filters.status || filters.chapter)
  const rows = useMemo(() => listRows(records, collapsed, filtering ? record => matches(collection, record, filters) : undefined),
    [records, collapsed, collection, filtering, filters])
  const timelines = useMemo(() => collection === 'timelines' ? folderOptions(records, 'timeline') : [], [collection, records])
  const tags = useMemo(() => (collection === 'characters' || categories)
    ? [...new Set(records.flatMap(record => record.tags))].sort((a, b) => a.localeCompare(b, 'zh-CN'))
    : [], [collection, categories, records])
  const currentEvents = useMemo(() => collection === 'timelines' ? new Map(records.filter(record => record.kind === 'timeline')
    .map(record => [record.id, reference(record, 'current_event_id')])) : null, [collection, records])
  const selection = records.find(record => record.id === active?.id)
  const parent = filters.timeline || (selection && (isFolder(selection) ? selection.id : selection.parent_id)) || timelines[0]?.id || null
  const searchLabel = collection === 'timelines' ? '搜索事件' : collection === 'worldbuilding' ? '搜索设定标题' : `搜索${module.item}`

  function start(next: Operation) {
    setError('')
    setFeedback('')
    setOperation(next)
  }

  function expand(id: string | null) {
    if (!id) return
    const parents = new Map(records.map(record => [record.id, record.parent_id]))
    setCollapsed(previous => {
      const next = new Set(previous)
      let ancestor: string | null = id
      while (ancestor) {
        next.delete(ancestor)
        ancestor = parents.get(ancestor) ?? null
      }
      return next
    })
  }

  async function deleteResource(record: Resource) {
    setError('')
    setFeedback('')
    setDeleting(true)
    try {
      await remove(collection, record)
    } catch (failure) {
      setError(explain(failure))
    } finally {
      setDeleting(false)
    }
  }

  return <section className="library-sidebar" aria-label={`${module.title}资源`}>
    <div className="library-sidebar-tools">
      <div className="library-actions">
        <button type="button" className="primary-button" disabled={collection === 'timelines' && !timelines.length}
          onClick={() => start({ mode: 'create', kind: module.kind, parent })}>新建{module.item}</button>
        {categories && <button type="button" onClick={() => start({ mode: 'create', kind: 'category', parent })}>新建分类</button>}
        {collection === 'timelines' && <button type="button" onClick={() => start({ mode: 'create', kind: 'timeline', parent: null })}>新建时间线</button>}
        {collection === 'corpus' && <button type="button" onClick={() => start({ mode: 'import', parent })}>导入文件</button>}
      </div>
      <label className="library-field">{searchLabel}
        <input type="search" value={filters.query} onChange={event => setFilters({ ...filters, query: event.target.value })} />
      </label>
      {(collection === 'characters' || categories) && tags.length > 0 && <SelectField label="按标签筛选" value={filters.tag}
        empty="全部标签" options={tags.map(tag => ({ id: tag, label: tag }))} set={tag => setFilters({ ...filters, tag })} />}
      {collection === 'timelines' && timelines.length > 0 && <SelectField label="按时间线查看" value={filters.timeline}
        empty="全部时间线" options={timelines} set={timeline => setFilters({ ...filters, timeline })} />}
      {collection === 'foreshadowing' && <>
        <SelectField label="按状态筛选" value={filters.status} empty="全部状态" options={statusOptions} set={status => setFilters({ ...filters, status })} />
        <SelectField label="按关联章节筛选" value={filters.chapter} empty="全部章节" options={chapterOptions(resources.chapters, resources.volumes)}
          set={chapter => setFilters({ ...filters, chapter })} />
      </>}
      {error && <p className="library-error" role="alert">{error}</p>}
      {feedback && <p className="library-feedback" role="status">{feedback}</p>}
    </div>
    {rows.length ? <ul className="library-rows">
      {rows.map(({ record, depth, hasChildren }) => {
        const current = record.parent_id !== null && currentEvents?.get(record.parent_id) === record.id
        const expanded = !collapsed.has(record.id)
        const time = record.kind === 'event' ? text(record, 'time') : ''
        const actions: RowAction[] = [{ label: '重命名', run: () => start({ mode: 'rename', resource: record }) }]
        if (categories || record.kind === 'event') actions.push({ label: '移动', run: () => start({ mode: 'move', resource: record }) })
        if (isFolder(record)) actions.push({ label: `新建${module.item}`, run: () => start({ mode: 'create', kind: module.kind, parent: record.id }) })
        if (record.kind === 'category') {
          actions.push({ label: '新建子分类', run: () => start({ mode: 'create', kind: 'category', parent: record.id }) })
          if (collection === 'corpus') actions.push({ label: '导入文件', run: () => start({ mode: 'import', parent: record.id }) })
        }
        if (!deleting) actions.push({ label: '删除', danger: true, run: () => { void deleteResource(record) } })
        const status = record.kind === 'foreshadowing' ? statusOf(record) : undefined
        return <li key={record.id} className="library-row" style={{ '--library-depth': depth } as CSSProperties}>
          <ResourceRow title={record.title} folder={isFolder(record)} selected={active?.id === record.id}
            open={() => open(collection, record.id)} actions={actions} hint={time || undefined}
            expanded={expanded} toggle={hasChildren && !filtering ? () => setCollapsed(previous => {
              const next = new Set(previous)
              if (expanded) next.add(record.id)
              else next.delete(record.id)
              return next
            }) : undefined}
            handle={current ? <span className="library-badge" title="当前剧情时间">当前</span>
              : status && <span className="library-badge" data-status={status}>{statuses[status]}</span>} />
        </li>
      })}
    </ul> : <p className="library-empty">{filtering ? '没有匹配的资源。' : collection === 'timelines' ? '先新建时间线，再添加事件。' : '还没有内容，开始新建吧。'}</p>}
    {operation && <OperationDialog {...props} operation={operation} cancel={() => setOperation(null)} done={(message, destination, created) => {
      setOperation(null)
      setFeedback(message)
      expand(destination)
      if (created) {
        setFilters(emptyFilters)
        open(collection, created.id)
      }
    }} />}
  </section>
}

function OperationDialog({ cancel, collection, create, done, operation, resources, update }: LibraryProps & {
  operation: Operation; cancel: () => void; done: (message: string, destination: string | null, created?: Resource) => void
}) {
  const original = 'resource' in operation ? operation.resource : null
  const [title, setTitle] = useState(original?.title ?? '')
  const [parent, setParent] = useState(original?.parent_id ?? ('parent' in operation ? operation.parent : null))
  const [file, setFile] = useState<File | null>(null)
  const records = resources[collection]
  const itemKind = operation.mode === 'create' ? operation.kind : original?.kind
  const event = itemKind === 'event'
  const canPickParent = operation.mode !== 'rename' && (hasCategories(collection) || event)
  const heading = operation.mode === 'import' ? '导入语料' : operation.mode === 'move' ? '移动资源' : operation.mode === 'rename' ? '重命名资源'
    : `新建${itemKind === 'category' ? '分类' : itemKind === 'timeline' ? '时间线' : modules[collection].item}`

  async function save() {
    if (operation.mode === 'create' || operation.mode === 'import') {
      const kind = operation.mode === 'create' ? operation.kind : 'corpus'
      const data: Partial<Resource> = { kind, parent_id: parent, order: nextOrder(records, parent) }
      if (operation.mode === 'import') {
        if (!file) throw new Error('请选择文件。')
        Object.assign(data, await readCorpusFile(file))
      } else {
        data.title = title.trim()
        if (!data.title) throw new Error('标题不能为空。')
        if (kind === 'character') data.body = characterBody
      }
      const created = await create(collection, data)
      done(operation.mode === 'import' ? '语料已导入。' : '资源已新建。', parent, created)
      return
    }
    const previous = operation.resource
    const latest = records.find(record => record.id === previous.id)
    if (!latest) throw new Error('资源已不存在。')
    if (operation.mode === 'rename' && !title.trim()) throw new Error('标题不能为空。')
    if (operation.mode === 'move' && event && parent !== latest.parent_id) {
      const timeline = records.find(record => record.id === latest.parent_id)
      if (timeline && reference(timeline, 'current_event_id') === latest.id) throw new Error('请先取消此事件的当前剧情时间标记。')
    }
    const draft = operation.mode === 'rename' ? { ...previous, title: title.trim() }
      : parent === previous.parent_id ? previous : { ...previous, parent_id: parent, order: nextOrder(records, parent) }
    const patch = editPatch(previous, draft, latest)
    if (Object.keys(patch).length) {
      await update(collection, previous.id, patch)
      done(operation.mode === 'move' ? '资源已移动。' : '标题已保存。', parent)
    } else {
      cancel()
    }
  }

  return <FormDialog title={heading} submitLabel={operation.mode === 'import' ? '导入' : operation.mode === 'create' ? '创建' : '保存'} cancel={cancel} submit={save}>
    {(operation.mode === 'create' || operation.mode === 'rename') && <TextField label="标题" value={title} set={setTitle} required />}
    {canPickParent && <SelectField label={event ? '所属时间线' : '所属分类'} value={parent ?? ''} set={id => setParent(id || null)}
      options={folderOptions(records, event ? 'timeline' : 'category', operation.mode === 'move' ? original?.id : undefined)}
      empty={event ? '选择时间线' : '根目录'} required={event} />}
    {operation.mode === 'import' && <div className="library-field">
      <label className="library-field">本地 Markdown 或 TXT 文件
        <input type="file" accept=".md,.markdown,.txt" required aria-describedby="library-import-hint"
          onChange={event => setFile(event.target.files?.item(0) ?? null)} />
      </label>
      <span className="library-muted" id="library-import-hint">使用 UTF-8 编码。导入后，新语料正文保存在当前项目中。</span>
    </div>}
  </FormDialog>
}
