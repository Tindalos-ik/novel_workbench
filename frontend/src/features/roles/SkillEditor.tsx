import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { ApiError, explain } from '../../shared/api'
import { usePrompt } from '../../shared/Prompts'
import { roleApi, rolePreviewKey, roleSkillQueryOptions, roleSkillsQueryOptions } from './api'
import { RoleMarkdown } from './RoleMarkdown'
import { useDraftState } from './RoleEditor'
import type { DraftState } from './RoleEditor'
import './roles.css'

const maxSkillBytes = 24_000
export function SkillEditor({ skillId, onDraftState }: { skillId: string; onDraftState?: (state?: DraftState) => void }) {
  const client = useQueryClient()
  const prompt = usePrompt()
  const skill = useQuery(roleSkillQueryOptions(skillId))
  const [edit, setEdit] = useState<{ content: string; version: string; original: string }>()
  const [preview, setPreview] = useState(false)
  const [saved, setSaved] = useState(false)
  const save = useMutation({ mutationFn: ({ content, version }: { content: string; version: string }) => roleApi.saveSkill(skillId, content, version),
    onSuccess: next => {
      client.setQueryData(roleSkillQueryOptions(skillId).queryKey, next)
      void client.invalidateQueries({ queryKey: roleSkillsQueryOptions().queryKey, exact: true })
      void client.invalidateQueries({ queryKey: rolePreviewKey })
      setEdit(undefined); setPreview(false); setSaved(true)
    } })
  const dirty = edit?.content !== undefined && edit.content !== edit.original
  const size = edit ? new TextEncoder().encode(edit.content).byteLength : 0
  const conflict = Boolean(edit && skill.data?.version !== edit.version) || (save.error instanceof ApiError && save.error.status === 409)
  useDraftState(onDraftState, save.isPending ? 'saving' : dirty ? 'dirty' : undefined)
  async function startSaving() {
    if (!edit || !dirty || conflict || size > maxSkillBytes || save.isPending) return
    if (await prompt({ title: '保存工作台 Skill？', description: '所有小说共用。保存将更新 SKILL.md，影响后续角色会话和工作流。', action: '确认保存 Skill' })) {
      save.mutate(edit)
    }
  }
  async function discard() {
    if (dirty && !await prompt({ title: '放弃当前 Skill 草稿？', description: '未保存的修改将丢失。', action: '放弃并重新读取', danger: true })) return
    setEdit(undefined); setPreview(false); setSaved(false); save.reset(); void skill.refetch()
  }
  return <section className="role-workspace" aria-label="工作台 Skill">
    <header className="role-page-header"><div><h2>{skill.data?.name ?? skillId}</h2><p className="muted">工作台 Skill · 全局共享</p></div>
      {skill.data && <div className="role-inline">{edit ? <>
        <Button type="button" variant="outline" disabled={save.isPending} onClick={() => setPreview(previous => !previous)}>{preview ? '返回编辑' : 'Markdown 预览'}</Button>
        <Button type="button" variant="outline" disabled={save.isPending} onClick={() => void discard()}>放弃并重新读取</Button>
        <Button type="button" disabled={!dirty || conflict || size > maxSkillBytes || save.isPending} onClick={() => void startSaving()}>保存 Skill</Button>
      </> : <Button type="button" variant="outline" onClick={() => {
        const { content, version } = skill.data; setSaved(false); setEdit({ content, version, original: content })
      }}>编辑 Skill</Button>}</div>}
    </header>
    {skill.isPending && <p role="status">正在读取 SKILL.md…</p>}
    {skill.isError && <p className="error-text" role="alert">{explain(skill.error)} <button type="button" onClick={() => void skill.refetch()}>重试</button></p>}
    {saved && <p role="status">Skill 已保存。</p>}
    {edit && <section className="role-section" aria-label="Skill Markdown 编辑">
      <p className="muted">{dirty ? '未保存的修改' : '没有修改'} · {size.toLocaleString()} / {maxSkillBytes.toLocaleString()} UTF-8 字节</p>
      {conflict && <p className="error-text" role="alert">磁盘版本已变更。请先复制草稿，再重新读取。</p>}
      {!conflict && save.isError && <p className="error-text" role="alert">{explain(save.error)}</p>}
      {size > maxSkillBytes && <p role="alert" className="error-text">内容超过 Skill 的字节数限制。</p>}
      {preview ? <RoleMarkdown text={edit.content} /> : <textarea className="role-instructions" aria-label="Skill 内容" rows={18} spellCheck={false} readOnly={save.isPending}
        value={edit.content} onChange={event => setEdit({ ...edit, content: event.target.value })} />}
    </section>}
    {!edit && skill.data && <section className="role-section" aria-label="Skill Markdown 内容">
      {!skill.data.enabled && <p className="role-warning">此 Skill 已停用。</p>}
      <RoleMarkdown text={skill.data.content} />
    </section>}
  </section>
}
