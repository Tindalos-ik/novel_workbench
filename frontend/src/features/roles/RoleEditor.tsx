import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { ApiError, explain } from '../../shared/api'
import { usePrompt } from '../../shared/Prompts'
import { roleApi, rolePreviewKey, roleQueryOptions, rolesQueryOptions } from './api'
import type { Role, RoleDraft, RoleFormat, RoleOverrides } from './api'
import { RoleConfigPreview } from './RoleConfigPreview'
import { RoleMarkdown } from './RoleMarkdown'
import { ProviderSelect, RoleProviderFields } from './RoleProviderFields'
import { RoleResourceContext, RoleResourceRuleEditor } from './RoleResources'
import { RoleIcon } from './RoleSelector'
import { RoleSkillPicker } from './RoleSkillPicker'
import { editableRole, emptyRole, formats, tagValues } from './model'
import './roles.css'

export type DraftState = 'dirty' | 'saving'
export interface RoleLaunchSelection { roleId?: string; roleDraft?: RoleDraft; roleTest?: boolean; role: RoleDraft }
interface Props {
  roleId?: string
  initialDraft?: RoleDraft
  projectId?: string
  onSaved?: (role: Role) => void
  onLaunch?: (selection: RoleLaunchSelection) => void
  onDraftState?: (state?: DraftState) => void
  onOpenSkill?: (id: string) => void
}

const instructionTemplate = '## 身份与职责\n\n说明你的创作职责与本次工作边界。\n\n## 工作方式\n\n先检查任务和已给资料。信息不足时标记待确认项，区分候选内容与正式设定。\n\n## 输出要求\n\n输出可供作者审阅的草稿或建议；未经确认不修改正式资源。\n'

export function useDraftState(notify: Props['onDraftState'], state?: DraftState) {
  const current = useRef(notify)
  current.current = notify
  useEffect(() => { current.current?.(state) }, [state])
  useEffect(() => () => current.current?.(), [])
}

export function RoleEditor({ roleId, initialDraft, projectId, onSaved, onLaunch, onDraftState, onOpenSkill }: Props) {
  const client = useQueryClient()
  const prompt = usePrompt()
  const query = useQuery({ ...roleQueryOptions(roleId ?? ''), enabled: Boolean(roleId) })
  const [edit, setEdit] = useState<{ draft: RoleDraft; version?: string } | null>(() => initialDraft ? { draft: initialDraft } : null)
  const [localSaved, setLocalSaved] = useState<Role>()
  const [rawTags, setRawTags] = useState<string>()
  const [showInstructions, setShowInstructions] = useState(false)
  const [previewContext, setPreviewContext] = useState<{ projectId?: string; overrides: RoleOverrides }>()
  const context = previewContext && previewContext.projectId === projectId ? previewContext.overrides : {}
  function updateContext(patch: RoleOverrides) {
    setPreviewContext(previous => ({ projectId, overrides: { ...(previous?.projectId === projectId ? previous?.overrides : undefined), ...patch } }))
  }
  const [validation, setValidation] = useState('')
  const saved = roleId ? query.data : localSaved
  const draft = edit?.draft ?? (saved ? editableRole(saved) : emptyRole)
  const changedElsewhere = Boolean(edit?.version && saved?.updatedAt !== edit.version)
  const save = useMutation({ mutationFn: (value: RoleDraft) => saved ? roleApi.update(saved.id, value) : roleApi.create(value),
    onSuccess: (role) => {
      setLocalSaved(role); setEdit(null); setRawTags(undefined)
      client.setQueryData(roleQueryOptions(role.id).queryKey, role)
      void client.invalidateQueries({ queryKey: rolesQueryOptions().queryKey })
      void client.invalidateQueries({ queryKey: rolePreviewKey })
      onSaved?.(role)
    } })
  useDraftState(onDraftState, save.isPending ? 'saving' : edit ? 'dirty' : undefined)

  function change<Key extends keyof RoleDraft>(name: Key, value: RoleDraft[Key]) {
    setEdit(previous => ({ version: previous ? previous.version : saved?.updatedAt, draft: { ...(previous?.draft ?? draft), [name]: value } }))
    setValidation('')
    if (save.error) save.reset()
  }
  async function reset() {
    if (!await prompt({ title: '放弃未保存的角色修改？', description: '重新载入将丢弃当前草稿。', action: '放弃修改', danger: true })) return
    setEdit(null); setRawTags(undefined); setValidation(''); save.reset()
    if (roleId) void query.refetch()
  }
  function validDraft() {
    if (!draft.name.trim()) { setValidation('角色名称不能为空。'); return false }
    if (draft.tags.length > 32 || draft.tags.some(tag => [...tag].length > 60)) { setValidation('最多 32 个标签，每个标签最多 60 个字符。'); return false }
    if (draft.timeout !== null && (!Number.isInteger(draft.timeout) || draft.timeout < 1 || draft.timeout > 86400)) {
      setValidation('超时必须为 1–86400 秒的整数，或留空。'); return false
    }
    if (draft.resourceRules.some(({ selector, count }) => selector === 'previous_chapters' && count != null && (!Number.isInteger(count) || count < 1 || count > 50))) {
      setValidation('前置章节数可留空；填写时必须为 1–50 的整数。'); return false
    }
    return true
  }
  const loading = Boolean(roleId && !saved && !edit && query.isPending)
  const unavailable = Boolean(roleId && !saved && !edit && query.isError)
  if (loading) return <section className="role-workspace"><p role="status">正在读取角色…</p></section>
  if (unavailable) return <section className="role-workspace"><p className="error-text" role="alert">{query.error instanceof ApiError && query.error.status === 404 ? '角色已删除或不存在。' : explain(query.error)}
    <button type="button" onClick={() => void query.refetch()}>重试</button></p></section>
  const previewSaved = saved && !edit
  return <section className="role-workspace" aria-label="角色编辑器">
    <form className="role-editor-form" onSubmit={event => {
      event.preventDefault()
      if (!save.isPending && !changedElsewhere && validDraft()) save.mutate({ ...draft, name: draft.name.trim() })
    }} onKeyDown={event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault(); event.stopPropagation(); if (edit && !save.isPending && !changedElsewhere) event.currentTarget.requestSubmit()
      }
    }}>
      <header className="role-page-header"><div className="role-identity"><RoleIcon role={draft} /><div><h2>{draft.name || '新建角色'}</h2>
        <p role="status" className="muted">{save.isPending ? '保存中…' : edit ? '未保存的修改' : saved ? '已保存' : '空白草稿'}</p></div></div>
        <div className="role-inline">
          <Button type="submit" disabled={!edit || save.isPending || changedElsewhere}>保存角色</Button>
          {edit && <Button type="button" variant="outline" disabled={save.isPending} onClick={() => void reset()}>放弃修改</Button>}
          {onLaunch && <>
            <Button type="button" variant="outline" disabled={!projectId || !saved?.enabled || save.isPending} onClick={() => {
              if (saved) onLaunch({ roleId: saved.id, role: saved })
            }}>{edit ? '用已保存配置创建会话' : '创建会话'}</Button>
            <Button type="button" variant="outline" disabled={!projectId || !draft.name.trim() || save.isPending} onClick={event => {
              if (event.currentTarget.form?.reportValidity() && validDraft()) onLaunch(previewSaved ? { roleId: saved.id, role: draft, roleTest: true } : { roleDraft: draft, role: draft, roleTest: true })
            }}>测试角色</Button>
          </>}
        </div>
      </header>
      {onLaunch && <p className="muted">{!projectId ? '请先打开小说项目。' : edit || !saved
        ? '测试使用当前草稿，不保证只读。' : '测试不保证只读。'}</p>}
      {changedElsewhere && <p className="role-warning" role="alert">角色已更新，当前无法保存。可复制草稿，或放弃修改后重新载入。</p>}
      {(validation || save.error) && <p className="error-text" role="alert">{validation || explain(save.error)}</p>}
      <fieldset className="role-editor-fields" disabled={save.isPending}>
        <section className="role-section" aria-label="角色基础信息"><h3>基础信息</h3>
          <div className="role-grid">
            <label className="role-field">角色名称<input value={draft.name} required maxLength={120} aria-label="角色名称" onChange={event => change('name', event.target.value)} /></label>
            <label className="role-field">分类<input value={draft.category} maxLength={80} onChange={event => change('category', event.target.value)} /></label>
            <label className="role-field">图标<input value={draft.icon} maxLength={64} placeholder="例如 ✒️；留空使用默认图标" onChange={event => change('icon', event.target.value)} /></label>
            <label className="role-field">颜色<input value={draft.color} maxLength={32} placeholder="#607DA5；留空使用主题色" onChange={event => change('color', event.target.value)} /></label>
            <label className="role-field role-wide">标签（逗号分隔）<input value={rawTags ?? draft.tags.join('，')} onChange={event => {
              setRawTags(event.target.value); change('tags', tagValues(event.target.value))
            }} /></label>
            <label className="role-field role-wide">职责简介<textarea rows={2} value={draft.description} maxLength={4000} onChange={event => change('description', event.target.value)} /></label>
            <label className="role-check"><input type="checkbox" checked={draft.enabled} onChange={event => change('enabled', event.target.checked)} />启用角色</label>
          </div>
        </section>
        <section className="role-section" aria-label="角色指令编辑">
          <div className="role-section-header"><h3>角色指令</h3><div className="role-inline">
            <button type="button" className="compact-button" aria-pressed={showInstructions} onClick={() => setShowInstructions(previous => !previous)}>{showInstructions ? '编辑指令' : 'Markdown 预览'}</button>
            <button type="button" className="compact-button" onClick={async () => {
              if (!draft.instructions.trim() || await prompt({ title: '用模板替换当前指令？', description: '将覆盖草稿中的现有指令。', action: '填入指令模板' })) {
                change('instructions', instructionTemplate); setShowInstructions(false)
              }
            }}>填入指令模板</button>
          </div></div>
          {showInstructions ? <RoleMarkdown text={draft.instructions} /> : <textarea className="role-instructions" aria-label="角色指令" spellCheck={false} rows={15}
            value={draft.instructions} maxLength={64000} placeholder="身份、职责和输出要求（Markdown）" onChange={event => change('instructions', event.target.value)} />}
        </section>
        <section className="role-section"><h3>运行配置</h3>
          <ProviderSelect label="默认 Provider" value={draft.provider ?? ''} empty="运行时明确选择" change={next => change('provider', next || null)} />
          <RoleProviderFields providerId={draft.provider} values={draft.config} projectId={projectId} onChange={next => change('config', next)} />
          <div className="role-grid">
            <label className="role-field">默认超时（秒）<input type="number" min={1} max={86400} step={1} value={draft.timeout ?? ''} onChange={event => {
              change('timeout', event.target.value === '' ? null : event.target.valueAsNumber)
            }} placeholder="留空表示不指定" /></label>
            <label className="role-field">默认输出格式<select value={draft.format ?? ''} onChange={event => change('format', (event.target.value || null) as RoleFormat | null)}>
              <option value="">不指定</option>{Object.entries(formats).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
          </div>
        </section>
        <section className="role-section"><h3>Skills</h3>
          <RoleSkillPicker value={draft.skills} ordered provider={draft.provider} onOpenSkill={onOpenSkill} onChange={next => change('skills', next)} />
        </section>
        <section className="role-section"><h3>默认小说资源规则</h3><RoleResourceRuleEditor value={draft.resourceRules} onChange={next => change('resourceRules', next)} /></section>
        <section className="role-section"><h3>有效配置预览</h3>
          <details key={projectId}><summary>预览上下文</summary>
            <RoleResourceContext projectId={projectId} chapter={context.chapter} volume={context.volume} entries={context.resourceRefs}
              onChapter={chapter => updateContext({ chapter })} onVolume={volume => updateContext({ volume })}
              onEntries={resourceRefs => updateContext({ resourceRefs })} /></details>
          {!draft.provider && <ProviderSelect label="预览 Provider" value={context.provider ?? ''} empty="选择 Provider" change={provider => updateContext({ provider: provider || undefined })} />}
          <RoleConfigPreview projectId={projectId} roleId={previewSaved ? saved.id : undefined} roleDraft={previewSaved ? undefined : draft}
            overrides={draft.provider && context.provider ? { ...context, provider: undefined } : context} />
        </section>
      </fieldset>
    </form>
  </section>
}
