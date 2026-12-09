import { useState } from 'react'
import type { FormEvent } from 'react'
import { Button } from '@/components/ui/button'
import { explain, projects } from '../../shared/api'
import { Modal } from '../../shared/Prompts'
import type { Project } from '../../shared/workbench'

export type ProjectMode = 'create' | 'open' | 'edit'
const titles = { create: '创建小说项目', open: '打开小说项目', edit: '编辑项目信息' }

export function ProjectDialog({ mode, project, close, complete }: {
  mode: ProjectMode; project?: Project; close: () => void; complete: (project: Project) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [baseline] = useState(project)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const text = (name: string) => String(form.get(name) ?? '').trim()
    const path = text('path')
    const data = { title: text('title'), author: text('author'), description: text('description') }
    if ((mode !== 'edit' && !path) || (mode !== 'open' && !data.title)) { setError('请填写必填内容。'); return }
    setBusy(true)
    setError('')
    try {
      const result = mode === 'create' ? await projects.create({ ...data, path })
        : mode === 'open' ? await projects.open(path) : await projects.update(baseline!, data)
      complete(result)
    } catch (error) { setError(explain(error)); setBusy(false) }
  }
  return <Modal title={titles[mode]} close={() => { if (!busy) close() }}>
    <form onSubmit={(event) => void submit(event)} className="dialog-form">
      {mode !== 'edit' && <label>本地项目目录<input name="path" autoFocus required placeholder="例如 D:/小说/新作品" aria-describedby="project-path-help" />
        <small id="project-path-help">{mode === 'create' ? '填写本机绝对路径，目录须不存在或为空。' : '填写含有 project.json 的项目目录。'}</small>
      </label>}
      {mode !== 'open' && <>
        <label>小说名称<input name="title" required defaultValue={baseline?.title} autoFocus={mode === 'edit'} /></label>
        <label>作者<input name="author" defaultValue={baseline?.author} /></label>
        <label>简介<textarea name="description" rows={3} defaultValue={baseline?.description} /></label>
      </>}
      {error && <p className="error-text" role="alert">{error}</p>}
      <div className="dialog-actions"><Button variant="outline" type="button" disabled={busy} onClick={close}>取消</Button><Button type="submit" disabled={busy}>{busy ? '处理中…' : titles[mode]}</Button></div>
    </form>
  </Modal>
}
