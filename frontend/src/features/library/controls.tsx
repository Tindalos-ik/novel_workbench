import { useState, type ReactNode } from 'react'
import type { Collection, ModuleProps, Resource } from '../../shared/workbench'
import { explain } from '../../shared/api'
import { Modal } from '../../shared/Prompts'
import { statuses, wordsFromInput } from './model'

export function FormDialog({ title, submitLabel = '保存', cancel, submit, children }: {
  title: string
  submitLabel?: string
  cancel: () => void
  submit: () => Promise<void>
  children: ReactNode
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  return (
    <Modal title={title} close={() => { if (!busy) cancel() }}>
      <form className="library-form" onSubmit={async event => {
        event.preventDefault()
        if (busy) return
        setError('')
        setBusy(true)
        try {
          await submit()
        } catch (failure) {
          setError(explain(failure))
        } finally {
          setBusy(false)
        }
      }}>
        <fieldset className="library-form-fields" disabled={busy}>{children}</fieldset>
        {error && <p className="library-error" role="alert">{error}</p>}
        <footer className="dialog-actions">
          <button type="button" disabled={busy} onClick={cancel}>取消</button>
          <button type="submit" className="primary-button" disabled={busy}>{busy ? '正在保存…' : submitLabel}</button>
        </footer>
      </form>
    </Modal>
  )
}

export function TextField({ label, value, set, multiline = false, required = false }: {
  label: string; value: string; set: (value: string) => void; multiline?: boolean; required?: boolean
}) {
  return <label className="library-field">{label}
    {multiline
      ? <textarea rows={3} value={value} onChange={event => set(event.target.value)} required={required} />
      : <input value={value} onChange={event => set(event.target.value)} required={required} />}
  </label>
}

export function TextList({ label, initial, set }: { label: string; initial: string[]; set: (value: string[]) => void }) {
  const [value, setValue] = useState(() => initial.join('，'))
  return <label className="library-field">{label}
    <input value={value} placeholder="用逗号分隔" onChange={event => {
      setValue(event.target.value)
      set(wordsFromInput(event.target.value))
    }} />
  </label>
}

export type Option = { id: string; label: string }

export function SelectField({ label, value, options, empty, set, required }: {
  label: string; value: string; options: Option[]; empty: string; set: (value: string) => void; required?: boolean
}) {
  return <label className="library-field">{label}
    <select value={value} onChange={event => set(event.target.value)} required={required}>
      <option value="">{empty}</option>
      {value && !options.some(option => option.id === value) && <option value={value}>资源不可用（{value}）</option>}
      {options.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
    </select>
  </label>
}

export const statusOptions: Option[] = Object.entries(statuses).map(([id, label]) => ({ id, label }))
export const asOptions = (records: Resource[]): Option[] => records.map(record => ({ id: record.id, label: record.title }))

export function chapterOptions(chapters: Resource[], volumes: Resource[]): Option[] {
  const titles = new Map(volumes.map(volume => [volume.id, volume.title]))
  return chapters.map(chapter => {
    const volume = titles.get(chapter.parent_id ?? '')
    return { id: chapter.id, label: volume ? `${volume} / ${chapter.title}` : chapter.title }
  })
}

export function ReferencesField({ label, value, options, set }: {
  label: string; value: string[]; options: Option[]; set: (ids: string[]) => void
}) {
  return <fieldset className="library-group">
    <legend>{label}</legend>
    <ul className="library-reference-edit">
      {value.map(id => {
        const name = options.find(option => option.id === id)?.label ?? `资源不可用（${id}）`
        return <li key={id}>{name}<button type="button" aria-label={`移除${label}：${name}`}
          onClick={() => set(value.filter(item => item !== id))}>移除</button></li>
      })}
    </ul>
    <SelectField label={`添加${label}`} value="" empty="选择资源，可逐项添加" options={options.filter(option => !value.includes(option.id))}
      set={id => { if (id) set([...value, id]) }} />
  </fieldset>
}

export function ReferenceList({ collection, value, resources, open }: {
  collection: Collection; value: string[]; resources: Resource[]; open: ModuleProps['open']
}) {
  return value.length ? <ul className="library-reference-list">
    {value.map(id => <li key={id}><ResourceLink collection={collection} id={id} resources={resources} open={open} /></li>)}
  </ul> : <span className="library-muted">未关联</span>
}

export function ResourceLink({ collection, id, resources, open }: {
  collection: Collection; id: string | null; resources: Resource[]; open: ModuleProps['open']
}) {
  const target = id && resources.find(resource => resource.id === id)
  return target
    ? <button className="library-link" type="button" onClick={() => open(collection, target.id)}>{target.title}</button>
    : <span className="library-muted">{id ? `资源不可用（${id}）` : '未关联'}</span>
}
