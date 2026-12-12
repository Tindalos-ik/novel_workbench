import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { explain } from '../../shared/api'
import { Modal } from '../../shared/Prompts'
import { roleApi, rolePreviewKey, roleQueryOptions, rolesQueryOptions } from './api'
import type { Role, RoleDraft, RoleImportResult } from './api'
import { RoleIcon, RoleSummary, roleProvidersQuery, roleUnavailable } from './RoleSelector'
import { filterRoles } from './model'
import './roles.css'

interface Props {
  projectId?: string
  onOpenRole: (id: string) => void
  onNewRole: (draft?: RoleDraft) => void
  onLaunch?: (role: Role) => void
}

export function RoleList({ projectId, onOpenRole, onNewRole, onLaunch }: Props) {
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('')
  const [tag, setTag] = useState('')
  const [dialog, setDialog] = useState<'templates' | 'import' | Role>()
  const [notice, setNotice] = useState<string[]>()
  const client = useQueryClient()
  const roles = useQuery(rolesQueryOptions())
  const providers = useQuery(roleProvidersQuery())
  const update = useMutation({ mutationFn: ({ role, copy }: { role: Role; copy?: boolean }) => copy ? roleApi.copy(role.id) : roleApi.update(role.id, { enabled: !role.enabled }),
    onSuccess: (role, vars) => {
      client.setQueryData(roleQueryOptions(role.id).queryKey, role)
      void client.invalidateQueries({ queryKey: rolesQueryOptions().queryKey })
      void client.invalidateQueries({ queryKey: rolePreviewKey })
      if (vars.copy) onOpenRole(role.id)
    } })
  const download = useMutation({ mutationFn: async (role: Role) => {
    const exported = await roleApi.export(role.id)
    const url = URL.createObjectURL(new Blob([JSON.stringify(exported, null, 2)], { type: 'application/json' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `role-${role.id}.json`
    link.click()
    // The Firefox download needs the URL to survive the click task.
    setTimeout(() => URL.revokeObjectURL(url), 0)
  } })
  const items = roles.data ?? []
  const matches = filterRoles(items, search, category, tag)
  const categories = [...new Set(items.map(role => role.category).filter(Boolean))].sort()
  const tags = [...new Set(items.flatMap(role => role.tags))].sort()
  return <section className="role-workspace" aria-label="角色管理">
    <header className="role-page-header"><h2>Agent 角色</h2>
      <div className="role-inline"><Button type="button" onClick={() => onNewRole()}>新建角色</Button>
        <Button type="button" variant="outline" onClick={() => setDialog('templates')}>角色模板</Button>
        <Button type="button" variant="outline" onClick={() => setDialog('import')}>导入角色</Button></div>
    </header>
    <div className="role-inline role-list-controls">
      <input type="search" aria-label="搜索角色" placeholder="搜索角色名称、简介或标签" value={search} onChange={event => setSearch(event.target.value)} />
      <select aria-label="角色分类筛选" value={category} onChange={event => setCategory(event.target.value)}>
        <option value="">全部分类</option>{categories.map(item => <option key={item}>{item}</option>)}
      </select>
      <select aria-label="角色标签筛选" value={tag} onChange={event => setTag(event.target.value)}>
        <option value="">全部标签</option>{tags.map(item => <option key={item}>{item}</option>)}
      </select>
    </div>
    {notice && <div className="role-issues" role="status"><ul>{notice.map((message, index) => <li key={index}>{message}</li>)}</ul>
      <button type="button" className="compact-button" onClick={() => setNotice(undefined)}>关闭通知</button></div>}
    {(update.error || download.error) && <p className="error-text" role="alert">{explain(update.error ?? download.error)}</p>}
    {roles.isPending && <p role="status">正在读取角色…</p>}
    {roles.isError && <p className="error-text" role="alert">{explain(roles.error)} <button type="button" onClick={() => void roles.refetch()}>重试</button></p>}
    {roles.isSuccess && matches.length === 0 && <p className="muted">{items.length ? '没有匹配的角色。' : '暂无角色。'}</p>}
    <div className="role-card-grid">{matches.map(role => {
      const provider = providers.data?.find(item => item.id === role.provider)
      const warning = roleUnavailable(role, providers.data)
      return <article key={role.id} className="role-card role-stack" aria-label={role.name}>
        <header className="role-identity"><RoleIcon role={role} /><div><h3>{role.name}</h3>
          <span className="muted">{role.category || '未分类'} · {role.enabled ? '已启用' : '已禁用'}</span></div></header>
        {role.description && <p className="role-card-description">{role.description}</p>}
        <RoleSummary role={role} provider={provider} />
        {warning && role.enabled && <small className="role-warning">{warning}</small>}
        {role.tags.length > 0 && <ul className="role-tags">{role.tags.map(item => <li key={item}>{item}</li>)}</ul>}
        <div className="role-inline role-card-actions">
          <button type="button" className="compact-button" onClick={() => onOpenRole(role.id)}>编辑角色</button>
          {onLaunch && <button type="button" className="compact-button" disabled={!projectId || !role.enabled} title={!projectId ? '请先打开小说项目' : undefined} onClick={() => onLaunch(role)}>创建会话</button>}
          <button type="button" className="compact-button" disabled={update.isPending} onClick={() => update.mutate({ role, copy: true })}>复制角色</button>
          <button type="button" className="compact-button" disabled={update.isPending} onClick={() => update.mutate({ role })}>{role.enabled ? '停用角色' : '启用角色'}</button>
          <button type="button" className="compact-button" disabled={download.isPending} onClick={() => download.mutate(role)}>导出角色</button>
          <button type="button" className="compact-button role-danger" onClick={() => setDialog(role)}>删除角色</button>
        </div>
      </article>
    })}</div>
    {dialog === 'templates' && <TemplateLibrary close={() => setDialog(undefined)} select={draft => { setDialog(undefined); onNewRole(draft) }} />}
    {dialog === 'import' && <ImportDialog close={() => setDialog(undefined)} complete={result => {
      client.setQueryData(roleQueryOptions(result.role.id).queryKey, result.role)
      void client.invalidateQueries({ queryKey: rolesQueryOptions().queryKey })
      void client.invalidateQueries({ queryKey: rolePreviewKey })
      setNotice(['已导入并停用。启用前请检查指令、权限和依赖。', ...result.warnings])
      setDialog(undefined)
      onOpenRole(result.role.id)
    }} />}
    {typeof dialog === 'object' && <DeleteDialog role={dialog} close={() => setDialog(undefined)} removed={id => {
      client.removeQueries({ queryKey: roleQueryOptions(id).queryKey, exact: true })
      void client.invalidateQueries({ queryKey: rolesQueryOptions().queryKey })
      void client.invalidateQueries({ queryKey: rolePreviewKey })
      setNotice(['角色定义已删除。'])
      setDialog(undefined)
    }} />}
  </section>
}

function TemplateLibrary({ close, select }: { close: () => void; select: (draft: RoleDraft) => void }) {
  const query = useQuery({ queryKey: ['roles', 'templates'], queryFn: ({ signal }) => roleApi.templates(signal), retry: false })
  return <Modal title="角色模板" description="选择模板创建草稿。" close={close}>
    {query.isPending && <p role="status">正在读取模板…</p>}
    {query.isError && <p className="error-text" role="alert">{explain(query.error)} <button type="button" onClick={() => void query.refetch()}>重试</button></p>}
    <div className="role-dialog-scroll role-stack">{query.data?.map(template => <article className="role-card role-stack" key={template.id}>
      <header className="role-identity"><RoleIcon role={template.draft} /><h3>{template.name}</h3></header><p>{template.description}</p>
      {template.suggestedSkills.length > 0 && <p className="muted">建议搭配：{template.suggestedSkills.join('、')}</p>}
      <div><button type="button" className="compact-button" aria-label={`使用模板 ${template.name}`} onClick={() => select(template.draft)}>使用模板</button></div>
    </article>)}</div>
  </Modal>
}

function DeleteDialog({ role, close, removed }: { role: Role; close: () => void; removed: (id: string) => void }) {
  const [confirmed, setConfirmed] = useState(false)
  const impact = useQuery({ queryKey: ['roles', 'impact', role.id], queryFn: ({ signal }) => roleApi.impact(role.id, signal), retry: false, gcTime: 0 })
  const remove = useMutation({ mutationFn: () => roleApi.remove(role.id, confirmed), onSuccess: () => removed(role.id),
    onError: () => { setConfirmed(false); void impact.refetch() } })
  const data = impact.data
  const needsConfirmation = !!data && (data.workflows.length + data.activeSessions.length + data.activeExecutions.length > 0)
  return <Modal title={`删除角色「${role.name}」`} close={close} busy={remove.isPending}
    description="仅删除角色定义，保留历史与资源。">
    <div className="role-stack">
      {impact.isFetching && <p role="status">正在检查引用和运行中的任务…</p>}
      {impact.isError && <p className="error-text" role="alert">{explain(impact.error)} <button type="button" onClick={() => void impact.refetch()}>重新检查</button></p>}
      {data && <div className="role-dialog-scroll role-stack">
        <p>历史会话 {data.sessions.length} · 工作流执行记录 {data.executions.length} · 引用工作流 {data.workflows.length}</p>
        {data.workflows.length > 0 && <><strong>以下工作流下次运行将提示角色缺失</strong><ul>
          {data.workflows.map(flow => <li key={`${flow.projectId}:${flow.id}`}>{flow.name || flow.id}（项目 {flow.projectId}，节点 {flow.nodeIds.length} 个）</li>)}
        </ul></>}
        {(data.activeSessions.length > 0 || data.activeExecutions.length > 0) && <>
          <p className="role-warning">删除不取消当前任务，保留配置快照。</p>
          <ul>{data.activeSessions.map(session => <li key={`${session.projectId}:${session.id}`}>会话：{session.title || session.id}（{session.status}）</li>)}
            {data.activeExecutions.map(run => <li key={`${run.projectId}:${run.id}`}>工作流执行：{run.workflowId} · {run.id}（{run.status}）</li>)}</ul>
        </>}
        {needsConfirmation && <label className="role-check"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />了解上述影响，仍要删除</label>}
      </div>}
      {remove.isError && <p className="error-text" role="alert">{explain(remove.error)}</p>}
      <div className="dialog-actions"><Button type="button" variant="outline" disabled={remove.isPending} onClick={close}>取消</Button>
        <Button type="button" variant="destructive" disabled={!data || impact.isFetching || impact.isError || remove.isPending || (needsConfirmation && !confirmed)} onClick={() => remove.mutate()}>确认删除角色</Button></div>
    </div>
  </Modal>
}

const maxImportBytes = 512 * 1024
function ImportDialog({ close, complete }: { close: () => void; complete: (result: RoleImportResult) => void }) {
  const [fileError, setFileError] = useState('')
  const [data, setData] = useState<object>()
  const [conflict, setConflict] = useState<'new' | 'replace'>('new')
  const check = useMutation({ mutationFn: (role: object) => roleApi.import(role, { preview: true }) })
  const save = useMutation({ mutationFn: async ({ role, choice }: { role: object; choice?: 'new' | 'replace' }) => {
    const result = await roleApi.import(role, { preview: false, conflict: choice })
    if (result.errors.length) throw new Error(result.errors.join('；'))
    return result
  }, onSuccess: complete })
  const result = check.data
  const busy = check.isPending || save.isPending
  async function select(file?: File) {
    if (!file) return
    setData(undefined); setFileError(''); setConflict('new'); check.reset(); save.reset()
    try {
      if (!file.size || file.size > maxImportBytes) throw new Error('请选择不超过 512 KiB 的非空 JSON 文件。')
      let payload: unknown
      try { payload = JSON.parse((await file.text()).replace(/^\uFEFF/, '')) }
      catch { throw new Error('无法解析 JSON。') }
      if (!payload || typeof payload !== 'object' || Array.isArray(payload)) throw new Error('应选择单个角色定义 JSON 对象。')
      setData(payload)
      check.mutate(payload)
    } catch (error) { setFileError(explain(error)) }
  }
  return <Modal title="导入角色" description="导入后默认停用。" close={close} busy={save.isPending}>
    <div className="role-stack">
      <label className="role-field">角色 JSON 文件<input type="file" accept=".json,application/json" disabled={busy} onChange={event => {
        const file = event.target.files?.[0]; event.target.value = ''; void select(file)
      }} /></label>
      {check.isPending && <p role="status">正在检查版本、配置限制与依赖…</p>}
      {(fileError || check.error || save.error) && <p className="error-text" role="alert">{fileError || explain(check.error ?? save.error)}</p>}
      {result && <div className="role-dialog-scroll role-stack">
        <strong>{result.role.name}</strong>{result.role.description && <p>{result.role.description}</p>}
        {result.errors.length > 0 && <ul className="error-text" role="alert">{result.errors.map((message, index) => <li key={index}>{message}</li>)}</ul>}
        {result.warnings.length > 0 && <ul className="role-warning">{result.warnings.map((message, index) => <li key={index}>{message}</li>)}</ul>}
        {result.conflict && <label className="role-field">角色 ID 已存在<select value={conflict} onChange={event => setConflict(event.target.value as 'new' | 'replace')}>
          <option value="new">作为新角色导入</option><option value="replace">替换同 ID 角色并停用</option></select></label>}
        {result.conflict && conflict === 'replace' && <p className="role-warning">已有引用不变，但该角色将停用。</p>}
      </div>}
      <div className="dialog-actions"><Button type="button" variant="outline" disabled={save.isPending} onClick={close}>取消</Button>
        <Button type="button" disabled={busy || !data || !result || result.errors.length > 0} onClick={() => {
          if (data && result) save.mutate({ role: data, choice: result.conflict ? conflict : undefined })
        }}>{result?.conflict && conflict === 'replace' ? '确认替换并停用' : '确认导入'}</Button></div>
    </div>
  </Modal>
}
