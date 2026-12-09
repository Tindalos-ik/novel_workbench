import * as Dialog from '@radix-ui/react-dialog'
import { X } from 'lucide-react'
import { createContext, useCallback, useContext, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { Button } from '@/components/ui/button'
import { explain } from './api'

export function Modal({ title, description, close, children, busy, onCloseAutoFocus }: {
  title: string; description?: string; close: () => void; children: ReactNode
  busy?: boolean; onCloseAutoFocus?: (event: Event) => void
}) {
  return <Dialog.Root open onOpenChange={(open) => { if (!open && !busy) close() }}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="dialog-box" onCloseAutoFocus={onCloseAutoFocus} {...(!description ? { 'aria-describedby': undefined } : {})}>
        <Dialog.Title className="dialog-title">{title}</Dialog.Title>
        <Dialog.Close className="icon-button dialog-close" aria-label="关闭弹窗" disabled={busy}><X size={17} /></Dialog.Close>
        {description && <Dialog.Description className="dialog-description">{description}</Dialog.Description>}
        {children}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}

type Question = {
  title: string; description?: string; action: string; danger?: boolean; field?: { label: string; initial?: string }
  submitTitle?: (title: string) => Promise<void>
  focusAfterSubmit?: () => HTMLElement | null
}
type Answer = string | true | undefined
const PromptContext = createContext<(question: Question) => Promise<Answer>>(async () => undefined)

export function Prompts({ children }: { children: ReactNode }) {
  const [question, setQuestion] = useState<Question | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const result = useRef<((value: Answer) => void) | null>(null)
  const ask = useCallback((next: Question) => {
    if (result.current) return Promise.resolve(undefined)
    return new Promise<Answer>((resolve) => { result.current = resolve; setQuestion(next) })
  }, [])
  function finish(value?: Answer) {
    const resolve = result.current
    result.current = null
    setQuestion(null)
    setBusy(false)
    setError('')
    resolve?.(value)
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    if (!question?.field) { finish(true); return }
    const value = String(new FormData(event.currentTarget).get('value') ?? '').trim()
    if (!value) return
    if (question.submitTitle) {
      setBusy(true)
      setError('')
      try { await question.submitTitle(value) }
      catch (error) { setError(explain(error)); setBusy(false); return }
    }
    finish(value)
  }
  return <PromptContext.Provider value={ask}>
    {children}
    {question && <Modal title={question.title} description={question.description} close={() => finish()} busy={busy} onCloseAutoFocus={(event) => {
      const target = question.focusAfterSubmit?.()
      if (!target?.isConnected || target.closest('[hidden]')) return
      event.preventDefault()
      target.focus({ preventScroll: true })
    }}>
      <form onSubmit={(event) => void submit(event)} className="dialog-form" aria-busy={busy}>
        {question.field && <label>{question.field.label}<input name="value" required pattern=".*\S.*" defaultValue={question.field.initial} readOnly={busy} autoFocus onFocus={(event) => event.currentTarget.select()} /></label>}
        {busy && <p role="status">正在创建…</p>}
        {error && <p className="error-text" role="alert">{error}</p>}
        <div className="dialog-actions">
          <Button type="button" variant="outline" disabled={busy} onClick={() => finish()} autoFocus={!question.field}>取消</Button>
          <Button type="submit" variant={question.danger ? 'destructive' : 'default'} disabled={busy}>{question.action}</Button>
        </div>
      </form>
    </Modal>}
  </PromptContext.Provider>
}

export const usePrompt = () => useContext(PromptContext)
