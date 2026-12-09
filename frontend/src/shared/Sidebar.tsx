import * as ContextMenu from '@radix-ui/react-context-menu'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import { ChevronDown, ChevronRight, Ellipsis, FileText, Folder, Search } from 'lucide-react'
import type { ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { explain } from './api'
import { usePrompt } from './Prompts'
import { editorId } from './resource'
import type { Collection, ModuleProps, Resource } from './workbench'

export function SidebarSearch({ value, change }: { value: string; change: (value: string) => void }) {
  return <label className="sidebar-search"><Search size={15} /><input type="search" placeholder="搜索标题" aria-label="搜索标题" value={value} onChange={(event) => change(event.target.value)} /></label>
}

export interface RowAction { label: string; run: () => void; danger?: boolean }

export function ResourceRow({ title, selected, open, actions, folder, toggle, expanded, hint, handle }: {
  title: string; selected: boolean; open: () => void; actions: RowAction[]; folder?: boolean; toggle?: () => void; expanded?: boolean; hint?: string; handle?: ReactNode
}) {
  const Icon = folder ? Folder : FileText
  return <ContextMenu.Root>
    <ContextMenu.Trigger asChild>
      <div className={'resource-row' + (selected ? ' selected' : '')}>
        {toggle && <button type="button" className="icon-button row-disclosure" aria-label={(expanded ? '折叠 ' : '展开 ') + title} aria-expanded={expanded} onClick={toggle}>
          {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>}
        <button type="button" className="resource-open" onClick={open} aria-current={selected ? 'page' : undefined} title={title}>
          <Icon size={15} /><span>{title}</span>{hint && <small>{hint}</small>}
        </button>
        {handle}
        {actions.length > 0 && <Dropdown.Root>
          <Dropdown.Trigger asChild><button type="button" className="icon-button row-more" aria-label={'更多操作：' + title}><Ellipsis size={16} /></button></Dropdown.Trigger>
          <Dropdown.Portal><Dropdown.Content className="menu-content" align="end" sideOffset={4}>
            {actions.map(({ label, run, danger }) => <Dropdown.Item key={label} className={'menu-item' + (danger ? ' error-text' : '')} onSelect={run}>{label}</Dropdown.Item>)}
          </Dropdown.Content></Dropdown.Portal>
        </Dropdown.Root>}
      </div>
    </ContextMenu.Trigger>
    {actions.length > 0 && <ContextMenu.Portal><ContextMenu.Content className="menu-content">
      {actions.map(({ label, run, danger }) => <ContextMenu.Item key={label} className={'menu-item' + (danger ? ' error-text' : '')} onSelect={run}>{label}</ContextMenu.Item>)}
    </ContextMenu.Content></ContextMenu.Portal>}
  </ContextMenu.Root>
}

export function useResourceActions(props: ModuleProps, onError: (message: string) => void) {
  const ask = usePrompt()
  async function run<T>(action: () => Promise<T>) {
    onError('')
    try { return await action() }
    catch (error) { onError(explain(error)); return undefined }
  }
  async function create(collection: Collection, label: string, data: Partial<Resource>) {
    let created: Resource | undefined
    await ask({
      title: '新建' + label, action: '新建', field: { label: '标题', initial: data.title },
      submitTitle: async (title) => {
        const result = await props.create(collection, { ...data, title })
        // Commit the new editor before dismissing the modal and releasing input.
        flushSync(() => props.open(collection, result.id))
        created = result
      },
      focusAfterSubmit: () => created ? document.getElementById(editorId({ collection, id: created.id })) : null,
    })
    return created
  }
  function actions(collection: Collection, resource: Resource): RowAction[] {
    return [
      { label: '重命名', run: () => { void (async () => {
        const title = await ask({ title: '重命名资源', action: '重命名', field: { label: '标题', initial: resource.title } })
        if (typeof title === 'string' && title !== resource.title) await run(() => props.update(collection, resource.id, { title }))
      })() } },
      { label: '删除', danger: true, run: () => { void run(() => props.remove(collection, resource)) } },
    ]
  }
  return { run, create, actions }
}
