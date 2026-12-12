import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { explain } from '../../shared/api'
import { rolePreviewQueryOptions } from './api'
import type { RoleDraft, RoleOverrides } from './api'
import { RoleSnapshotView } from './RoleSnapshotView'

interface Options { roleId?: string; roleDraft?: RoleDraft; overrides?: RoleOverrides; projectId?: string; roleTest?: boolean; enabled?: boolean }
export function useRolePreview({ roleId, roleDraft, overrides, projectId, roleTest, enabled = true }: Options) {
  return useQuery({
    ...rolePreviewQueryOptions({ roleId, roleDraft, roleOverrides: overrides, roleTest }, projectId),
    enabled: enabled && Boolean(roleId || roleDraft?.name.trim()),
  })
}

export function RoleConfigPreview({ roleId, roleDraft, overrides, projectId, roleTest, enabled = true }: Options) {
  const [open, setOpen] = useState(false)
  const query = useRolePreview({ roleId, roleDraft, overrides, projectId, roleTest, enabled: false })
  const available = enabled && Boolean(roleId || roleDraft?.name.trim())
  return <section className="role-embedded role-stack" aria-label="有效配置预览">
    <div className="role-inline">
      <button className="compact-button" type="button" disabled={!available || query.isFetching} onClick={() => { setOpen(true); void query.refetch() }}>
        {query.data ? '刷新有效配置' : '查看有效配置'}
      </button>
      {!available && <small className="muted">需要角色或名称</small>}
      {open && <button className="compact-button" type="button" onClick={() => setOpen(false)}>收起预览</button>}
    </div>
    {open && (query.isFetching ? <p role="status">正在解析有效配置…</p>
      : query.isError ? <p className="error-text" role="alert">{explain(query.error)}</p>
      : query.data ? <RoleSnapshotView snapshot={query.data} preview /> : <p className="muted">请重新预览配置</p>)}
  </section>
}
