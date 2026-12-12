import { useState } from 'react'
import type { FormEvent } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { agent } from '../agent/api'
import type { Session } from '../agent/api'
import { explain } from '../../shared/api'
import { Modal } from '../../shared/Prompts'
import { roleQueryOptions } from './api'
import type { RoleOverrides } from './api'
import type { RoleLaunchSource, RoleSessionSource } from './launch'
import { useRolePreview } from './RoleConfigPreview'
import { RoleOverridesEditor } from './RoleOverridesEditor'
import { RoleSelector } from './RoleSelector'
import { RoleSnapshotView } from './RoleSnapshotView'

export function RoleLaunch({ project, source, close, opened }: {
  project: string; source: RoleLaunchSource; close: () => void
  opened: (entry: Session, unsent?: string, failure?: string) => void
}) {
  const { roleDraft, roleTest } = source
  const [roleId, selectRole] = useState(roleDraft ? '' : source.roleId ?? '')
  const [overrides, setOverrides] = useState<RoleOverrides>({})
  const [task, setTask] = useState('')
  const definition = useQuery({ ...roleQueryOptions(roleId), enabled: !!roleId && !roleDraft })
  const role = roleDraft ?? definition.data
  const preview = useRolePreview({ roleId: roleId || undefined, roleDraft, overrides, projectId: project, roleTest, enabled: !!role })
  const snapshot = preview.data
  const submit = useMutation({ mutationFn: async (values: RoleSessionSource & { title: string }) => {
    const { title, ...selection } = values
    const entry = await agent.create(project, { ...selection, title })
    if (!roleTest) return { entry }
    try {
      await agent.message(project, entry.id, { text: task.trim() })
      return { entry }
    } catch (failure) {
      return { entry, unsent: task, failure: `测试会话已创建，未确认任务是否送达。请先检查会话记录，再决定是否重发：${explain(failure)}` }
    }
  } })
  const ready = role?.enabled && !!snapshot?.provider && !snapshot.errors.length && preview.isSuccess && !preview.isFetching
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!ready || !role || submit.isPending || (roleTest && !task.trim())) return
    const input = new FormData(event.currentTarget)
    const title = String(input.get('title') ?? '').trim() || `${roleTest ? '角色测试：' : ''}${role.name}`.slice(0, 120)
    const selection: RoleSessionSource = roleDraft ? { roleDraft, roleTest: true } : { roleId, roleTest: roleTest || undefined }
    submit.mutate({ ...selection, title, roleOverrides: overrides }, { onSuccess: ({ entry, unsent, failure }) => opened(entry, unsent, failure) })
  }
  return <Modal title={roleTest ? '测试 Agent 角色' : '新建角色会话'} close={close} busy={submit.isPending}>
    <div className="agent-role-launch">
      {!roleTest && <RoleSelector value={roleId} onChange={id => { selectRole(id); setOverrides({}); submit.reset() }} projectId={project} disabled={submit.isPending} />}
      {roleTest && role && !snapshot && <p><strong>{role.name}</strong> · {roleDraft ? '未保存草稿' : '已保存角色'}</p>}
      {definition.isError && <p className="error-text" role="alert">{explain(definition.error)}</p>}
      {roleId && !role && definition.isPending && <p role="status">正在读取角色…</p>}
      {role && !role.enabled && snapshot?.role.enabled !== false && <p role="alert" className="error-text">角色已禁用</p>}
      {role && <fieldset disabled={submit.isPending}><legend>会话覆盖</legend>
        <RoleOverridesEditor role={role} value={overrides} onChange={setOverrides} projectId={project} />
      </fieldset>}
      {role && preview.isFetching && <p role="status">正在解析角色配置…</p>}
      {preview.isError && <p className="error-text" role="alert">{explain(preview.error)} <button type="button" onClick={() => void preview.refetch()}>重新预览</button></p>}
      {snapshot && <section aria-label="有效角色配置"><h3>有效角色配置</h3><RoleSnapshotView snapshot={snapshot} preview /></section>}
      <form className="dialog-form" onSubmit={create}>
        <label>会话名称<input name="title" placeholder={role ? `${roleTest ? '角色测试：' : ''}${role.name}` : '选择角色后自动命名'} maxLength={120} disabled={submit.isPending} /></label>
        {roleTest && <label>测试任务<textarea rows={3} value={task} onChange={event => setTask(event.target.value)} required maxLength={24_000} disabled={submit.isPending} /></label>}
        {submit.isError && <p role="alert" className="error-text">{explain(submit.error)}</p>}
        <div className="dialog-actions"><button type="button" disabled={submit.isPending} onClick={close}>取消</button>
          <button type="submit" className="primary-button" disabled={!ready || submit.isPending || (roleTest && !task.trim())}>{roleTest ? '启动测试' : '创建角色会话'}</button></div>
      </form>
    </div>
  </Modal>
}
