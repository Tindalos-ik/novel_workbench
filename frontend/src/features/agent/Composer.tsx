import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, KeyboardEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AtSign, Paperclip, X } from 'lucide-react'
import { explain } from '../../shared/api'
import { Modal, usePrompt } from '../../shared/Prompts'
import type { Collection } from '../../shared/workbench'
import { agent, providerName } from './api'
import type { AgentResource, Attachment } from './api'

const categories: [Collection, string][] = [['chapters', '章节'], ['outlines', '大纲'], ['worldbuilding', '世界观'], ['characters', '人物'], ['timelines', '时间线'], ['foreshadowing', '伏笔'], ['corpus', '语料']]

export function ResourcePicker({ project, collection, setCollection, collections = categories, term, setTerm, search, close, choose, disabled, filter, showPaths = true }: {
  project: string; collection: Collection | ''; setCollection: (value: Collection | '') => void; collections?: [Collection, string][]
  term: string; setTerm: (value: string) => void; search?: React.Ref<HTMLInputElement>; close: () => void
  choose: (entry: AgentResource) => void; disabled?: (entry: AgentResource) => boolean; filter?: (entry: AgentResource) => boolean
  showPaths?: boolean
}) {
  const resources = useQuery({ queryKey: ['agent', project, 'resources', collection, term.trim()], retry: false,
    queryFn: ({ signal }) => agent.resources(project, { collection: collection || undefined, q: term.trim() || undefined, limit: 35 }, signal) })
  const matches = resources.data?.resources.filter(entry => collections.some(([id]) => id === entry.collection) && (!filter || filter(entry)))
  return <section className="agent-resource-picker" aria-label="引用小说资源">
    <div className="agent-toolbar">
      <select aria-label="资源分类" value={collection} onChange={event => setCollection(event.target.value as Collection | '')}>
        {collections.length > 1 && <option value="">全部资源</option>}
        {collections.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <input ref={search} aria-label="搜索可引用资源" type="search" placeholder="搜索资源名称" value={term} onChange={event => setTerm(event.target.value)} />
      <button type="button" className="icon-button" aria-label="关闭资源搜索" onClick={close}><X size={15} /></button>
    </div>
    {resources.isPending && <p role="status">正在搜索…</p>}
    {resources.isError && <p className="error-text" role="alert">{showPaths ? explain(resources.error) : '无法搜索小说资源。'} <button type="button" onClick={() => void resources.refetch()}>重试</button></p>}
    {matches?.map(entry => <button key={`${entry.collection}:${entry.id}`} type="button" className="agent-resource-result" disabled={disabled?.(entry)} onClick={() => choose(entry)}>
      <span>{entry.title}</span><small>{collections.find(([id]) => id === entry.collection)?.[1]}{showPaths && ` · ${entry.path}`}</small></button>)}
    {matches?.length === 0 && <p>没有匹配资源。</p>}
  </section>
}
const allowedImages = ['image/png', 'image/jpeg', 'image/webp', 'image/gif']
const allowedText = ['text/plain', 'text/markdown']
const maxFile = 2 * 1024 * 1024
const maxTotal = 4 * 1024 * 1024
export interface SelectedFile { file: File; mimeType: string }
export interface Draft { text: string; refs: AgentResource[]; files: SelectedFile[] }
export const emptyDraft: Draft = { text: '', refs: [], files: [] }

export function selectedFiles(previous: SelectedFile[], incoming: File[], images: boolean) {
  if (previous.length + incoming.length > 4) throw new Error('最多附加 4 个文件。')
  let total = previous.reduce((n, item) => n + item.file.size, 0)
  const next = incoming.map(file => {
    if (!file.size || [...file.name].length > 200) throw new Error(`附件为空或名称过长：${file.name}`)
    const mimeType = /\.md$/i.test(file.name) && (!file.type || file.type === 'text/plain') ? 'text/markdown'
      : /\.txt$/i.test(file.name) && !file.type ? 'text/plain' : file.type
    if (!allowedText.includes(mimeType) && !(images && allowedImages.includes(mimeType))) throw new Error(`不支持附件类型：${file.name}`)
    if (file.size > maxFile) throw new Error(`附件超过 2 MiB：${file.name}`)
    total += file.size
    if (total > maxTotal) throw new Error('附件总大小超过 4 MiB。')
    return { file, mimeType }
  })
  return [...previous, ...next]
}

export function attachment({ file, mimeType }: SelectedFile): Promise<Attachment> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const url = String(reader.result ?? ''), delimiter = url.indexOf(',')
      if (delimiter < 0) reject(new Error(`无法编码附件：${file.name}`))
      else resolve({ name: file.name, mimeType, data: url.slice(delimiter + 1) })
    }
    reader.onerror = reader.onabort = () => reject(new Error(`无法读取附件：${file.name}`))
    reader.readAsDataURL(file)
  })
}

export function Composer({ project, draft, change, images, disabled, children }: {
  project: string; draft: Draft; change: (next: Draft) => void; images: boolean; disabled: boolean; children: React.ReactNode
}) {
  const [picker, setPicker] = useState(false)
  const [collection, setCollection] = useState<Collection | ''>('')
  const [term, setTerm] = useState('')
  const [error, setError] = useState('')
  const text = useRef<HTMLTextAreaElement>(null)
  const fileField = useRef<HTMLInputElement>(null)
  const search = useRef<HTMLInputElement>(null)
  const at = useRef<{ start: number; end: number } | undefined>(undefined)
  function choose(entry: AgentResource) {
    if (draft.refs.some(r => r.id === entry.id && r.collection === entry.collection)) return
    if (draft.refs.length >= 12) return
    const marker = at.current
    at.current = undefined
    change({ ...draft, refs: [...draft.refs, entry], text: marker ? draft.text.slice(0, marker.start) + draft.text.slice(marker.end) : draft.text })
    setPicker(false); setTerm(''); text.current?.focus()
  }
  function typed(event: ChangeEvent<HTMLTextAreaElement>) {
    const value = event.target.value
    const end = event.target.selectionStart
    change({ ...draft, text: value })
    const match = /(?:^|\s)@([^\s@]*)$/.exec(value.slice(0, end))
    if (match) {
      at.current = { start: end - match[1].length - 1, end }
      setTerm(match[1]); setPicker(true)
    } else if (at.current) { at.current = undefined; setPicker(false); setTerm('') }
  }
  function exit(event: KeyboardEvent) {
    if (event.key === 'Escape' && picker) {
      event.stopPropagation(); at.current = undefined; setPicker(false); text.current?.focus()
    }
  }
  return <div className="agent-composer" onKeyDown={exit}>
    {picker && <ResourcePicker project={project} collection={collection} setCollection={setCollection} term={term} setTerm={setTerm} search={search}
      close={() => { at.current = undefined; setPicker(false) }} choose={choose}
      disabled={entry => draft.refs.length >= 12 || draft.refs.some(ref => ref.collection === entry.collection && ref.id === entry.id)} />}
    {picker && draft.refs.length >= 12 && <p>最多引用 12 个资源。</p>}
    {(draft.refs.length > 0 || draft.files.length > 0) && <ul className="agent-chips" aria-label="待发送引用和附件">
      {draft.refs.map(ref => <li key={`${ref.collection}:${ref.id}`} title={ref.path}><AtSign size={12} />{ref.title}<button type="button" className="icon-button" aria-label={`移除引用：${ref.title}`}
        onClick={() => change({ ...draft, refs: draft.refs.filter(item => item !== ref) })}><X size={13} /></button></li>)}
      {draft.files.map((item, index) => <li key={index}><Paperclip size={12} />{item.file.name}<button type="button" className="icon-button" aria-label={`移除附件：${item.file.name}`}
        onClick={() => change({ ...draft, files: draft.files.filter((_, i) => i !== index) })}><X size={13} /></button></li>)}
    </ul>}
    <textarea ref={text} aria-label="消息内容" placeholder="给 Agent 发消息… 输入 @ 引用小说资源" rows={3} value={draft.text} onChange={typed} disabled={disabled} />
    {error && <p role="alert" className="error-text">{error}</p>}
    {!images && draft.files.some(item => item.mimeType.startsWith('image/')) && <p role="alert" className="error-text">当前会话不支持图片，请移除图片后发送。</p>}
    <div className="agent-toolbar agent-composer-actions">
      <button type="button" className="compact-button" aria-expanded={picker} onClick={() => {
        at.current = undefined; setTerm(''); setPicker(open => !open); if (!picker) requestAnimationFrame(() => search.current?.focus())
      }} disabled={disabled}><AtSign size={15} /> 引用资源</button>
      <input type="file" hidden ref={fileField} multiple accept={[...allowedText, '.txt', '.md', ...(images ? allowedImages : [])].join(',')} onChange={event => {
        const incoming = Array.from(event.currentTarget.files ?? []); event.currentTarget.value = ''
        if (!incoming.length) return
        try { change({ ...draft, files: selectedFiles(draft.files, incoming, images) }); setError('') }
        catch (failure) { setError(explain(failure)) }
      }} />
      <button type="button" className="compact-button" disabled={disabled || draft.files.length >= 4} onClick={() => fileField.current?.click()}><Paperclip size={15} /> {images ? '附件 / 图片' : '文本附件'}</button>
      {children}
    </div>
  </div>
}

export function InstructionsEditor({ project, provider, close }: { project: string; provider: string; close: () => void }) {
  const key = ['agent', project, 'instructions', provider]
  const query = useQuery({ queryKey: key, queryFn: ({ signal }) => agent.instructions(project, provider, signal), retry: false, staleTime: Infinity })
  const [draft, setDraft] = useState<{ text: string; version: string | null } | null>(null)
  const ask = usePrompt()
  const client = useQueryClient()
  const save = useMutation({ mutationFn: (input: { text: string; version: string | null }) => agent.saveInstructions(project, provider, input.text, input.version),
    onSuccess: result => { client.setQueryData(key, result); setDraft(null) } })
  const over = !!draft && new TextEncoder().encode(draft.text).byteLength > 24_000
  async function reload() {
    if (draft && !await ask({ title: '丢弃未保存的指令草稿？', description: '重新读取磁盘上的指令文件。', action: '读取磁盘', danger: true })) return
    const result = await query.refetch()
    if (result.isSuccess) { save.reset(); setDraft(null) }
  }
  useEffect(() => {
    if (!draft) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [draft])
  return <Modal title={`${providerName(provider)} 项目指令`} close={() => {
    if (!draft) close()
    else void ask({ title: '丢弃未保存的指令草稿？', action: '丢弃并关闭', danger: true }).then(ok => { if (ok) close() })
  }} busy={save.isPending} description="编辑当前项目的指令文件。">
    <div className="dialog-form">
      {query.isPending && <p role="status">正在读取指令…</p>}
      {query.isError && <p className="error-text" role="alert">{explain(query.error)}</p>}
      {query.data && <><p><code>{query.data.path}</code>{query.data.version === null && ' · 尚未创建'}</p>
        <label>指令内容<textarea rows={10} spellCheck={false} readOnly={save.isPending} value={draft?.text ?? query.data.text}
          onChange={event => setDraft({ text: event.target.value, version: draft ? draft.version : query.data.version })} /></label></>}
      {over && <p className="error-text" role="alert">指令最多 24,000 字节（UTF-8）。</p>}
      {save.isError && <p className="error-text" role="alert">{explain(save.error)}</p>}
      {save.isSuccess && !draft && <p role="status">已保存到磁盘</p>}
      <div className="dialog-actions"><button type="button" disabled={save.isPending} onClick={() => void reload()}>重新读取磁盘</button>
        <button type="button" className="primary-button" disabled={!draft || over || save.isPending} onClick={() => draft && save.mutate(draft)}>保存项目指令</button></div>
    </div>
  </Modal>
}
