import { useMemo, useState } from 'react'
import { DndContext, KeyboardSensor, PointerSensor, closestCenter, pointerWithin, useSensor, useSensors } from '@dnd-kit/core'
import type { CollisionDetection, DragEndEvent } from '@dnd-kit/core'
import { SortableContext, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { ArrowRight, GripVertical, Plus } from 'lucide-react'
import { matches, ordered } from '../../shared/resource'
import { Modal } from '../../shared/Prompts'
import { ResourceRow, SidebarSearch, useResourceActions } from '../../shared/Sidebar'
import type { RowAction } from '../../shared/Sidebar'
import type { Collection, ModuleProps, Resource } from '../../shared/workbench'
import { outlineFor, scopeLabels } from '../outlines/links'
import { reorder } from './order'
import type { Placement } from './order'

const dragId = (item: Resource) => item.kind + ':' + item.id
const collision: CollisionDetection = (args) => {
  const dragged = args.active.data.current?.resource as Resource | undefined
  const containers = args.droppableContainers.filter((container) =>
    dragged?.kind === 'chapter' || (container.data.current?.resource as Resource | undefined)?.kind === 'volume')
  const local = { ...args, droppableContainers: containers }
  const direct = pointerWithin(local)
  return args.pointerCoordinates ? direct : closestCenter(local)
}
const dragA11y = {
  screenReaderInstructions: { draggable: '按空格开始排序，使用方向键移动，按空格放下，按 Escape 取消。也可使用更多操作菜单移动。' },
  announcements: {
    onDragStart: () => '开始排序。', onDragOver: () => '已移动到候选位置。',
    onDragEnd: () => '已结束拖动。', onDragCancel: () => '已取消拖动。',
  },
}

function SortableRow({ item, disabled, title, ...props }: Omit<Parameters<typeof ResourceRow>[0], 'handle' | 'folder'> & { item: Resource; disabled: boolean }) {
  const sortable = useSortable({ id: dragId(item), data: { resource: item }, disabled })
  return <div ref={sortable.setNodeRef} style={{ transform: CSS.Translate.toString(sortable.transform), transition: sortable.transition }}
    className={sortable.isDragging ? 'dragging-row' : sortable.isOver && !disabled ? 'drop-row' : undefined}>
    <ResourceRow {...props} title={title} folder={item.kind === 'volume'} handle={!disabled && <button className="icon-button drag-handle" type="button"
      ref={sortable.setActivatorNodeRef} {...sortable.attributes} {...sortable.listeners} aria-label={'拖动 ' + item.title} title={'拖动 ' + item.title}>
      <GripVertical size={15} />
    </button>} />
  </div>
}

export function ChaptersSidebar(props: ModuleProps & { wordsFor: (collection: Collection, resource: Resource) => number }) {
  const [search, setSearch] = useState('')
  const [closed, setClosed] = useState<Set<string>>(() => new Set())
  const [error, setError] = useState('')
  const [moving, setMoving] = useState(false)
  const [moveDialog, setMoveDialog] = useState<Resource | null>(null)
  const [target, setTarget] = useState('')
  const { resources, active, open, update, wordsFor } = props
  const { run, actions, create } = useResourceActions(props, setError)
  const volumes = useMemo(() => resources.volumes.slice().sort(ordered), [resources.volumes])
  const grouped = useMemo(() => {
    const groups = new Map<string | null, Resource[]>()
    for (const chapter of resources.chapters.slice().sort(ordered)) {
      const siblings = groups.get(chapter.parent_id)
      if (siblings) siblings.push(chapter)
      else groups.set(chapter.parent_id, [chapter])
    }
    return groups
  }, [resources.chapters])
  const chapterWords = (chapter: Resource) => wordsFor('chapters', chapter)
  const total = resources.chapters.reduce((sum, item) => sum + chapterWords(item), 0)
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }))
  const filtered = search.trim() !== ''
  function expand(id: string) { setClosed((current) => { const next = new Set(current); next.delete(id); return next }) }
  function toggle(id: string) { setClosed((current) => { const next = new Set(current); if (!next.delete(id)) next.add(id); return next }) }
  function newChapter(volume: Resource) {
    void create('chapters', '章节', { kind: 'chapter', parent_id: volume.id })
      .then((resource) => { if (resource) expand(volume.id) })
  }
  async function move(item: Resource, place: Placement) {
    if (moving) return
    const collection = item.kind === 'volume' ? 'volumes' : 'chapters'
    const patches = reorder(resources[collection], item, place)
    if (!patches.length) return
    setMoving(true)
    await run(async () => {
      for (const { resource, order, moved } of patches) {
        await update(collection, resource.id, { order, ...(moved && item.kind === 'chapter' ? { parent_id: place.parent } : {}) })
      }
    })
    if (place.parent) expand(place.parent)
    setMoving(false)
  }
  function dropped({ active, over }: DragEndEvent) {
    const item = active.data.current?.resource as Resource | undefined
    const destination = over?.data.current?.resource as Resource | undefined
    if (!item || !destination || item.id === destination.id) return
    if (item.kind === 'chapter' && destination.kind === 'volume') { void move(item, { parent: destination.id }); return }
    if (item.kind !== destination.kind) return
    const same = item.parent_id === destination.parent_id
    void move(item, { parent: destination.parent_id, anchor: destination.id, edge: same && ordered(item, destination) < 0 ? 'after' : 'before' })
  }
  function positionActions(item: Resource, siblings: Resource[]): RowAction[] {
    const index = siblings.findIndex((entry) => entry.id === item.id)
    const previous = siblings[index - 1], next = siblings[index + 1]
    return [
      ...(previous ? [{ label: '上移', run: () => { void move(item, { parent: item.parent_id, anchor: previous.id, edge: 'before' }) } }] : []),
      ...(next ? [{ label: '下移', run: () => { void move(item, { parent: item.parent_id, anchor: next.id, edge: 'after' }) } }] : []),
    ]
  }
  const chapterRows = (chapters: Resource[], all: Resource[]) => <SortableContext items={chapters.map(dragId)} strategy={verticalListSortingStrategy}>
    {chapters.map((chapter) => <SortableRow item={chapter} key={chapter.id} disabled={filtered || moving}
      title={'第 ' + (all.indexOf(chapter) + 1) + ' 章 · ' + chapter.title} hint={String(chapterWords(chapter))}
      selected={active?.id === chapter.id} open={() => open('chapters', chapter.id)}
      actions={[...positionActions(chapter, all), ...(volumes.some((volume) => volume.id !== chapter.parent_id) ? [{ label: '移至分卷…', run: () => {
        setTarget(volumes.find((volume) => volume.id !== chapter.parent_id)!.id); setMoveDialog(chapter)
      } }] : []), ...actions('chapters', chapter)]} />)}
  </SortableContext>
  const shown = volumes.filter((volume) => !filtered || matches(volume.title, search) || grouped.get(volume.id)?.some((chapter) => matches(chapter.title, search)))
  const unfiled = (grouped.get(null) ?? []).filter((chapter) => matches(chapter.title, search))
  return <section className="module-sidebar" aria-label="章节资源">
    <div className="sidebar-tools"><SidebarSearch value={search} change={setSearch} />
      <button type="button" className="compact-button" onClick={() => void create('volumes', '分卷', { kind: 'volume' })}><Plus size={15} /> 新建分卷</button>
    </div>
    <div className="summary-line">全书 <strong>{total}</strong> 字 · {resources.chapters.length} 章</div>
    {error && <p className="sidebar-error error-text" role="alert">{error}</p>}
    {moving && <p className="summary-line" role="status">正在保存排序…</p>}
    <DndContext sensors={sensors} collisionDetection={collision} onDragEnd={dropped} accessibility={dragA11y}>
      <SortableContext items={shown.map(dragId)} strategy={verticalListSortingStrategy}>
        {shown.map((volume) => {
          const all = grouped.get(volume.id) ?? []
          const chapters = !filtered || matches(volume.title, search) ? all : all.filter((chapter) => matches(chapter.title, search))
          const expanded = filtered || !closed.has(volume.id)
          const label = '第 ' + (volumes.indexOf(volume) + 1) + ' 卷 · ' + volume.title
          return <div className="volume-group" key={volume.id}>
            <SortableRow item={volume} disabled={filtered || moving} title={label} selected={active?.id === volume.id}
              open={() => open('volumes', volume.id)} toggle={() => toggle(volume.id)} expanded={expanded} hint={String(all.reduce((sum, item) => sum + chapterWords(item), 0))}
              actions={[{ label: '新建章节', run: () => newChapter(volume) }, ...positionActions(volume, volumes), ...actions('volumes', volume)]} />
            {expanded && <div className="volume-children">{chapterRows(chapters, all)}
              {!filtered && <button className="tree-add" type="button" aria-label={'新建章节：' + volume.title} onClick={() => newChapter(volume)}><Plus size={13} /> 新建章节</button>}
            </div>}
          </div>
        })}
        {unfiled.length > 0 && <div className="volume-group"><p className="summary-line">未归卷</p>{chapterRows(unfiled, grouped.get(null)!)}</div>}
      </SortableContext>
    </DndContext>
    {!shown.length && !unfiled.length && <p className="sidebar-empty">{filtered ? '没有匹配的章节或分卷。' : '先创建分卷，再添加章节。'}</p>}
    {moveDialog && <Modal title="移动章节" description={'将「' + moveDialog.title + '」移到目标分卷末尾。'} close={() => setMoveDialog(null)}>
      <form className="dialog-form" onSubmit={(event) => { event.preventDefault(); setMoveDialog(null); void move(moveDialog, { parent: target }) }}>
        <label>目标分卷<select value={target} onChange={(event) => setTarget(event.target.value)}>{volumes.filter((volume) => volume.id !== moveDialog.parent_id).map((volume) => <option key={volume.id} value={volume.id}>{volume.title}</option>)}</select></label>
        <div className="dialog-actions"><button type="button" onClick={() => setMoveDialog(null)}>取消</button><button className="primary-button">移动</button></div>
      </form>
    </Modal>}
  </section>
}

export function ChapterDetails(props: ModuleProps) {
  const [error, setError] = useState('')
  const { create } = useResourceActions(props, setError)
  const { active, resources, open } = props
  if (!active || (active.kind !== 'chapter' && active.kind !== 'volume')) return null
  const scope = active.kind
  const found = outlineFor(resources.outlines, scope, active.id)
  const target = resources.volumes.find((volume) => volume.id === active.parent_id)
  return <div className="document-links">
    {target && <button type="button" className="compact-button" onClick={() => open('volumes', target.id)}>{target.title}</button>}
    <button type="button" className="compact-button" onClick={() => {
      if (found) open('outlines', found.id)
      else void create('outlines', scopeLabels[scope], { kind: 'outline', title: active.title + ' · ' + scopeLabels[scope], meta: { scope, target_id: active.id } })
    }}>{found ? '打开' : '新建'}{scopeLabels[scope]} <ArrowRight size={14} /></button>
    {error && <span className="error-text" role="alert">{error}</span>}
  </div>
}
