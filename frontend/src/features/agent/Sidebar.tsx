import { useDeferredValue, useState } from 'react'
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ContactRound, Ellipsis, Plus, Search, Settings2 } from 'lucide-react'
import { Modal, usePrompt } from '../../shared/Prompts'
import { explain } from '../../shared/api'
import { agent, isActive, preferenceKey, providerName, providersKey, sessionKey, sessionsKey, statusLabels } from './api'
import type { Session } from './api'

const pageSize = 30
export function SessionStatus({ session }: { session: Session }) {
  return <span className={`agent-status ${session.status}`}><span className="agent-status-dot" />{statusLabels[session.status] ?? session.status}</span>
}

function SessionDialog({ project, initial, close, saved, useRole }: {
  project: string; initial?: Session; close: () => void; saved: (session: Session) => void; useRole: () => void
}) {
  const providers = useQuery({ queryKey: providersKey, queryFn: ({ signal }) => agent.providers(signal), enabled: !initial, retry: false })
  const preferences = useQuery({ queryKey: preferenceKey(project), queryFn: ({ signal }) => agent.preferences(project, signal), enabled: !initial, retry: false })
  const [selected, setSelected] = useState('')
  const supported = providers.data?.filter(item => item.available) ?? []
  const defaultId = preferences.data?.effectiveDefaultProvider
  const defaultUnavailable = !!defaultId && !!providers.data && !supported.some(item => item.id === defaultId)
  const id = initial?.provider ?? supported.find(item => item.id === (selected || defaultId))?.id
  const submit = useMutation({ mutationFn: (data: { title: string; group: string }) => initial
    ? agent.patch(project, initial.id, data)
    : agent.create(project, { provider: id!, title: data.title || undefined, group: data.group || undefined }), onSuccess: saved })
  return <Modal title={initial ? '重命名与分组' : '新建 Agent 会话'} close={close} busy={submit.isPending}>
    {!initial && <div className="agent-toolbar agent-create-mode"><button type="button" className="compact-button" onClick={useRole}>使用角色创建</button></div>}
    <form className="dialog-form" onSubmit={event => {
      event.preventDefault()
      if (!id || submit.isPending) return
      const data = new FormData(event.currentTarget)
      submit.mutate({ title: String(data.get('title') ?? '').trim(), group: String(data.get('group') ?? '').trim() })
    }}>
      {!initial && <label>Agent 适配器<select value={id ?? ''} onChange={event => setSelected(event.target.value)}>
        <option value="">{providers.isPending || preferences.isPending ? '正在读取…' : supported.length ? '选择可用适配器' : '没有可用适配器'}</option>
        {providers.data?.map(item => <option key={item.id} value={item.id} disabled={!item.available}>{providerName(item.id)}{item.available ? '' : '（不可用）'}</option>)}
      </select></label>}
      {providers.isError && <p role="alert" className="error-text">{explain(providers.error)}</p>}
      {!initial && defaultUnavailable && <p role="status">默认 Agent（{providerName(defaultId)}）不可用，请选择其他适配器。</p>}
      {!initial && preferences.isError && <p role="alert" className="error-text">无法读取默认 Agent。{explain(preferences.error)}</p>}
      <label>会话名称<input name="title" defaultValue={initial?.title} placeholder="未命名会话" required={!!initial} pattern={initial ? '.*\\S.*' : undefined} maxLength={120} autoFocus /></label>
      <label>分组<input name="group" defaultValue={initial?.group ?? ''} placeholder="未分组" maxLength={80} /></label>
      {submit.isError && <p role="alert" className="error-text">{explain(submit.error)}</p>}
      <div className="dialog-actions"><button type="button" disabled={submit.isPending} onClick={close}>取消</button>
        <button type="submit" className="primary-button" disabled={!id || submit.isPending}>{initial ? '保存' : '创建会话'}</button></div>
    </form>
  </Modal>
}

export function AgentSidebar({ project, active, rolesActive, open, removed, settings, manageRoles, useRole }: {
  project: string; active: string; rolesActive: boolean; open: (session: Session) => void; removed: (sid: string) => void
  settings: () => void; manageRoles: () => void; useRole: () => void
}) {
  const [term, setTerm] = useState('')
  const [group, setGroup] = useState('')
  const [showWorkflow, setShowWorkflow] = useState(false)
  const [archived, setArchived] = useState(false)
  const [edit, setEdit] = useState<Session | 'new' | null>(null)
  const q = useDeferredValue(term.trim())
  const grouped = useDeferredValue(group.trim())
  const client = useQueryClient()
  const ask = usePrompt()
  const list = useInfiniteQuery({ queryKey: [...sessionsKey(project), q, grouped, archived], retry: false, initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => agent.sessions(project, { q: q || undefined, group: grouped || undefined, archived, limit: pageSize, offset: pageParam }, signal),
    getNextPageParam: (last, _pages, offset) => last.length === pageSize ? offset + pageSize : undefined,
    refetchInterval: query => query.state.data?.pages.some(page => page.some(sess => isActive(sess.status))) ? 3500 : false,
  })
  const rows = new Map((list.data?.pages.flat() ?? []).filter(entry => showWorkflow || entry.source !== 'workflow' || entry.id === active).map(entry => [entry.id, entry]))
  const groups = new Map<string, Session[]>()
  for (const row of rows.values()) {
    const label = row.source === 'workflow' ? '工作流会话' : row.group || ''
    const set = groups.get(label)
    if (set) set.push(row)
    else groups.set(label, [row])
  }
  function changed(session: Session) {
    client.setQueryData(sessionKey(project, session.id), session)
    void client.invalidateQueries({ queryKey: sessionsKey(project) })
  }
  const mutation = useMutation({ mutationFn: async ({ entry, remove }: { entry: Session; remove?: boolean }) => {
    if (!remove) return changed(await agent.patch(project, entry.id, { archived: !entry.archived }))
    await agent.remove(project, entry.id)
    removed(entry.id)
    client.removeQueries({ queryKey: sessionKey(project, entry.id), exact: true })
    void client.invalidateQueries({ queryKey: sessionsKey(project) })
  } })
  async function remove(entry: Session) {
    if (await ask({ title: `删除「${entry.title}」？`, description: '关闭进程并删除此会话记录。', action: '删除会话', danger: true })) mutation.mutate({ entry, remove: true })
  }
  return <div className="agent-sidebar-content">
    <div className="agent-sidebar-actions"><button type="button" className="compact-button" onClick={() => setEdit('new')}><Plus size={15} /> 新建会话</button>
      <button type="button" className="icon-button" title="Agent 设置" aria-label="Agent 设置" onClick={settings}><Settings2 size={16} /></button></div>
    <button type="button" className="compact-button agent-manage-roles" onClick={manageRoles} aria-current={rolesActive ? 'page' : undefined}><ContactRound size={15} /> 角色管理</button>
    <label className="sidebar-search"><Search size={14} /><input type="search" aria-label="搜索会话" placeholder="搜索会话或消息" value={term} onChange={event => setTerm(event.target.value)} /></label>
    <div className="agent-sidebar-filter"><input type="search" aria-label="按分组筛选" placeholder="按分组筛选" value={group} onChange={event => setGroup(event.target.value)} />
      <label><input type="checkbox" checked={archived} onChange={event => setArchived(event.target.checked)} /> 已归档</label></div>
    <label className="agent-sidebar-filter"><input type="checkbox" checked={showWorkflow} onChange={event => setShowWorkflow(event.target.checked)} /> 显示工作流会话</label>
    {list.isPending && <p className="sidebar-empty" role="status">正在读取会话…</p>}
    {list.isError && <p className="error-text" role="alert">{explain(list.error)} <button type="button" onClick={() => void list.refetch()}>重试</button></p>}
    {mutation.isError && <p className="error-text" role="alert">{explain(mutation.error)}</p>}
    {list.isSuccess && !rows.size && <p className="sidebar-empty">{q || grouped ? '没有匹配的会话。' : archived ? '没有已归档会话。' : '尚未新建会话。'}</p>}
    {Array.from(groups, ([groupName, entries]) => <section key={groupName} aria-label={groupName || '未分组'}>
      <h2 className="agent-group-label">{groupName || '未分组'}</h2>
      {entries.map(entry => <div key={entry.id} className={`agent-session-row ${entry.id === active ? 'selected' : ''}`}>
        <button type="button" className="agent-session-select" onClick={() => open(entry)} aria-current={entry.id === active ? 'true' : undefined}>
          <strong title={entry.title}>{entry.title}</strong><small><SessionStatus session={entry} /> · {providerName(entry.provider)}
            {entry.roleTest ? ' · 角色测试' : entry.roleSnapshot ? ` · 角色：${entry.roleSnapshot.role.name}` : ''}</small>
          <time dateTime={entry.updatedAt} title="最近活动">{new Date(entry.updatedAt).toLocaleString()}</time>
        </button>
        {entry.source !== 'workflow' && <Dropdown.Root><Dropdown.Trigger asChild><button type="button" className="icon-button" aria-label={`会话操作：${entry.title}`}><Ellipsis size={17} /></button></Dropdown.Trigger>
          <Dropdown.Portal><Dropdown.Content className="menu-content" align="start" sideOffset={4}>
            <Dropdown.Item className="menu-item" onSelect={() => setEdit(entry)}>重命名与分组</Dropdown.Item>
            <Dropdown.Item className="menu-item" disabled={isActive(entry.status) || mutation.isPending} onSelect={() => mutation.mutate({ entry })}>{entry.archived ? '取消归档' : '归档会话'}</Dropdown.Item>
            <Dropdown.Item className="menu-item error-text" disabled={isActive(entry.status) || mutation.isPending} onSelect={() => void remove(entry)}>删除会话</Dropdown.Item>
          </Dropdown.Content></Dropdown.Portal></Dropdown.Root>}
      </div>)}
    </section>)}
    {list.hasNextPage && <button type="button" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>加载更多会话</button>}
    {edit && <SessionDialog project={project} initial={edit === 'new' ? undefined : edit} close={() => setEdit(null)} useRole={() => { setEdit(null); useRole() }} saved={entry => {
      changed(entry); setEdit(null)
      if (edit === 'new') { setArchived(false); setTerm(''); setGroup(''); open(entry) }
    }} />}
  </div>
}
