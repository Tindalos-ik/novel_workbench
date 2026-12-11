import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Copy, Download, FileCheck2, GitBranch, Save } from 'lucide-react'
import { ApiError, explain, resourceApi } from '../../shared/api'
import { usePrompt } from '../../shared/Prompts'
import type { Project } from '../../shared/workbench'
import type { ResourceRef } from '../agent/api'
import { workflowKey, workflows } from './api'
import type { Artifact, Json } from './api'
import type { DraftState } from './Editor'
import { refName } from './Fields'
import type { Resources } from './Fields'
import { download, refList, text } from './model'
import { Badge, Content, ResourceLinks } from './RunView'

const editable = ['draft', 'pending_review', 'approved', 'rejected']
const applicable = ['draft', 'pending_review', 'approved', 'apply_uncertain']
const applyLabels: Record<string, string> = { artifact: '确认保留产物', draft: '保存资源草稿', create: '确认创建正式资源', update: '确认更新正式资源' }
type Edit = { name: string; body: string; status: string; version?: string }
export function ArtifactView({ id, project, resources, visible, draftState, openResource, openRun, localDirty }: {
  id: string; project: Project; resources: Resources; visible: boolean; draftState: DraftState
  openResource: (ref: ResourceRef) => void; openRun: (id: string) => void; localDirty: (ref: ResourceRef) => boolean
}) {
  const base = workflowKey(project.id), cacheKey = [...base, 'artifact', id]
  const client = useQueryClient()
  const ask = usePrompt()
  const [draft, edit] = useState<Edit>()
  const [error, setError] = useState('')
  const [notice, notify] = useState('')
  const [comparing, setComparing] = useState(false)
  const model = useQuery({ queryKey: cacheKey, queryFn: ({ signal }) => workflows.artifact(project.id, id, signal), enabled: visible })
  const artifact = model.data
  const json = artifact?.format === 'json'
  const mode = artifact?.effect?.mode ?? 'artifact'
  const target = refList(artifact?.effect?.target)[0] ?? refList(artifact?.effect?.resource)[0]
  const targetVersion = [artifact?.effect?.target, artifact?.effect?.resource].flatMap(value =>
    value && typeof value === 'object' && !Array.isArray(value) && typeof value.version === 'string' ? [value.version] : []).at(0)
  const before = useQuery({ queryKey: [...cacheKey, 'target', target?.collection, target?.id], enabled: visible && !!target && comparing,
    queryFn: () => resourceApi.get(project.id, target!.collection, target!.id), staleTime: 0 })
  const fail = (failure: unknown) => { setError(explain(failure)); notify('') }
  function update(next: Artifact) {
    client.setQueryData(cacheKey, next)
    void client.invalidateQueries({ queryKey: [...base, 'artifacts'] })
    void client.invalidateQueries({ queryKey: [...base, 'run-artifacts', next.execution_id] })
    void client.invalidateQueries({ queryKey: [...base, 'events', next.execution_id] })
  }
  const save = useMutation({ mutationFn: ({ name, status, content, version }: { name: string; status?: string; content: Json; version?: string }) =>
    workflows.editArtifact(project.id, id, { name, content, status, updated_at: version }),
  onSuccess: next => { update(next); edit(undefined); setError(''); notify('产物已保存。') }, onError: fail })
  const apply = useMutation({ mutationFn: async ({ current, expected }: { current: Artifact; expected?: string }) => {
    if (mode === 'update' && target) {
      if (localDirty(target)) throw new Error('目标文档有未保存的本地编辑。请先处理文档草稿，再应用产物。')
      const fresh = await resourceApi.get(project.id, target.collection, target.id)
      if (expected && fresh.version !== expected) throw new Error('目标资源在确认期间发生变更，请重新对照后再操作。')
      if (current.status !== 'apply_uncertain' && fresh.version !== targetVersion) throw new Error('正式资源已在产生此草稿之后修改，或未冻结目标版本。请按最新原文重新生成产物。')
    }
    return workflows.applyArtifact(project.id, id, { confirmed: true, ...(current.updated_at && { updated_at: current.updated_at }) })
  }, onSuccess: next => {
    update(next); setComparing(false); setError(''); notify('产物已应用。')
    if (next.application?.resource && (mode === 'create' || mode === 'update')) {
      void client.invalidateQueries({ queryKey: ['resources', project.id, next.application.resource.collection] })
    }
  }, onError: failure => {
    fail(failure); void model.refetch(); if (target && comparing) void before.refetch()
  } })
  const busy = save.isPending || apply.isPending
  const tabKey = `artifact:${id}`
  const original = artifact ? json ? JSON.stringify(artifact.content, null, 2) : text(artifact.content) : ''
  const dirty = !!draft && !!artifact && (draft.name !== artifact.name || draft.body !== original || draft.status !== artifact.status)
  useEffect(() => { draftState(tabKey, busy ? 'saving' : dirty ? 'dirty' : undefined) }, [busy, dirty, draftState, tabKey])
  useEffect(() => () => draftState(tabKey), [draftState, tabKey])
  if (!artifact) return model.isError ? <p className="workspace-error" role="alert">{explain(model.error)} <button type="button" onClick={() => void model.refetch()}>重试</button></p> : <p className="wf-pad" role="status">正在读取创作产物…</p>
  const { name, content, status } = artifact
  const stale = !!draft?.version && draft.version !== artifact.updated_at
  const canApply = applicable.includes(status) && !draft && !busy
  const body = draft?.body ?? original
  const targetChanged = status !== 'apply_uncertain' && status !== 'applied' && typeof targetVersion === 'string' && !!before.data && before.data.version !== targetVersion
  const application = artifact.application
  const applicationRefs = refList(application?.resource)
  function persist() {
    if (!draft || busy || stale) return
    if (!draft.name.trim()) { fail(new Error('产物名称不能为空。')); return }
    let result: Json = draft.body
    if (json) {
      try { result = JSON.parse(draft.body) as Json } catch { fail(new Error('内容不是有效的 JSON。')); return }
    }
    setError(''); notify('')
    save.mutate({ name: draft.name.trim(), status: draft.status !== status ? draft.status : (draft.body !== original || draft.name !== name) ? undefined : status, content: result, version: draft.version })
  }
  async function confirmApply() {
    if (!artifact || !canApply) return
    setError(''); notify('')
    let expected: string | undefined
    if (mode === 'update') {
      if (!target) { fail(new Error('产物没有有效的更新目标。')); return }
      if (!targetVersion && status !== 'apply_uncertain') { fail(new Error('产物未冻结目标版本，请重新生成产物。')); return }
      if (localDirty(target)) { fail(new Error('目标文档有未保存的本地编辑，不能应用产物。')); return }
      setComparing(true)
      if (!comparing || before.isFetching) return
      if (!before.data) { fail(new Error('未能读取目标资源，请先重新读取进行对照。')); return }
      if (targetChanged) { fail(new Error('正式资源已在生成产物后修改，不能覆盖。')); return }
      expected = before.data.version
    }
    const description = mode === 'update' && target ? `将当前产物应用到正式资源「${refName(resources, target)}」。如目标版本发生变化，本次操作将停止。`
      : mode === 'create' ? '按下方资源配置和当前产物内容新建正式小说资源。' : '不覆盖正式小说资源。'
    if (await ask({ title: `${applyLabels[mode] ?? '应用产物'}？`, description, action: applyLabels[mode] ?? '应用产物', danger: mode === 'update' || mode === 'create' })) apply.mutate({ current: artifact, expected })
  }
  return <section className="wf-screen" aria-label="创作产物">
    <header className="wf-heading"><div><small>创作产物 · {artifact.type} · {artifact.format}</small><h1>{name}</h1></div><div className="wf-actions">
      <Badge status={status} /><button type="button" onClick={() => openRun(artifact.execution_id)}><GitBranch size={14} /> 来源运行</button>
      <button type="button" onClick={() => void navigator.clipboard.writeText(body).then(() => notify('已复制。')).catch(fail)}><Copy size={14} /> 复制</button>
      <button type="button" onClick={() => download(name, json ? 'json' : artifact.format === 'markdown' ? 'md' : 'txt', body)}><Download size={14} /> 导出</button></div></header>
    <div className="wf-toolbar wf-actions">
      {!draft && editable.includes(status) && <button type="button" disabled={busy} onClick={() => { setError(''); edit({ name, body: original, status, version: artifact.updated_at }) }}>编辑产物</button>}
      {draft && <><button type="button" className="primary-button" disabled={!dirty || busy || stale} onClick={persist}><Save size={14} /> 保存产物</button>
        <button type="button" disabled={busy} onClick={() => {
          if (!dirty) { edit(undefined); return }
          void ask({ title: '丢弃产物编辑？', action: '丢弃编辑', danger: true }).then(ok => { if (ok) edit(undefined) })
        }}>退出编辑</button></>}
      {canApply && <button type="button" disabled={before.isFetching || targetChanged} className="primary-button" onClick={() => void confirmApply()}><FileCheck2 size={14} />
        {mode === 'update' && !comparing ? '对照正式资源后应用' : applyLabels[mode] ?? '应用产物'}</button>}
    </div>
    {(error || model.isError) && <div className="workspace-error" role="alert">{error || explain(model.error)}
      {(model.isError || save.error instanceof ApiError && save.error.status === 409) && <button type="button" onClick={() => void model.refetch()}>重新读取产物</button>}</div>}
    {notice && <p className="wf-pad" role="status">{notice}</p>}
    <div className="wf-scroll"><div className="wf-artifact wf-stack">
      <p className="muted">{mode === 'update' ? '应用后才会更新正式资源。' : mode === 'create' ? '应用后才会创建正式资源。' : '此产物与正式小说资源分开保存。'}</p>
      <ResourceLinks refs={[...refList(artifact.resources), ...refList(target), ...applicationRefs]} resources={resources} open={openResource} />
      {mode === 'create' && <details open><summary>创建目标与字段</summary><pre>{text({ target: artifact.effect?.target, resource: artifact.effect?.resource })}</pre></details>}
      {comparing && (before.isFetching || before.isError || targetChanged) && <p className={before.isError || targetChanged ? 'error-text' : 'muted'} role={before.isError || targetChanged ? 'alert' : 'status'}>
        {targetChanged ? '正式资源已变更，不能应用此产物。' : before.isError ? <>{explain(before.error)} <button type="button" onClick={() => void before.refetch()}>重新读取目标</button></> : '正在读取正式资源…'}</p>}
      {application?.path && <p>已保存草稿：<code>{application.path}</code></p>}
      {status === 'apply_uncertain' && <p className="error-text">上次写入结果未确认。再次确认将使用服务端记录核对结果，不创建第二份资源。</p>}
      {stale && <p className="error-text" role="alert">服务端产物已更新。请先复制本地改动，再退出编辑并重新读取。</p>}
      {draft && <div className="wf-actions"><label className="wf-field">产物名称<input value={draft.name} disabled={busy} onChange={event => edit({ ...draft, name: event.target.value })} /></label>
        <label className="wf-field">审阅状态<select value={draft.status} disabled={busy} onChange={event => edit({ ...draft, status: event.target.value })}>
          <option value="draft">草稿</option><option value="pending_review">待审阅</option><option value="approved">已确认</option><option value="rejected">已拒绝</option></select></label></div>}
      <div className={`wf-review-columns${comparing && before.data ? ' wf-compare' : ''}`}>
        {comparing && before.data && <article className="wf-reading"><h2>正式资源 · {before.data.title}</h2><Content value={before.data.body} markdown project={project} open={openResource} failed={fail} /></article>}
        <article className="wf-reading"><h2>{draft ? '编辑产物内容' : '待保存内容'}</h2>{draft ? <textarea aria-label="产物内容" value={body} disabled={busy} onChange={event => edit({ ...draft, body: event.target.value })} />
          : <Content value={content} markdown={artifact.format === 'markdown'} project={project} open={openResource} failed={fail} />}</article>
      </div>
    </div></div>
  </section>
}
