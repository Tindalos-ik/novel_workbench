import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import { EditorSelection, EditorState, Prec, Transaction } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import { defaultKeymap, history, historyKeymap, redo, undo } from '@codemirror/commands'
import { markdown } from '@codemirror/lang-markdown'
import { HighlightStyle, syntaxHighlighting } from '@codemirror/language'
import { openSearchPanel, search, searchKeymap } from '@codemirror/search'
import { tags } from '@lezer/highlight'
import { Bold, Eye, Heading, Italic, Pencil, Quote, Redo2, Save, Search, Undo2 } from 'lucide-react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { usePreferences } from '../../app/preferences'
import type { Draft } from './drafts'

const phrases = EditorState.phrases.of({
  Find: '查找', Replace: '替换', next: '下一处', previous: '上一处', all: '全选匹配项',
  'match case': '区分大小写', regexp: '正则表达式', 'by word': '整词匹配', replace: '替换', 'replace all': '全部替换',
  close: '关闭', 'current match': '当前匹配项', 'on line': '所在行', 'Go to line': '跳转到行', go: '跳转',
  'replaced match on line $': '已替换第 $ 行的匹配项', 'replaced $ matches': '已替换 $ 处匹配项',
})

const editorTheme = EditorView.theme({
  '&': { height: '100%', color: 'var(--fg)', background: 'transparent' },
  '&.cm-focused': { outline: 'none' },
  '.cm-scroller': { fontFamily: 'var(--writing-font)', lineHeight: 'var(--editor-line-height)', overflow: 'auto' },
  '.cm-content': { maxWidth: '76ch', width: '100%', padding: '1.4rem 2rem 6rem', marginInline: 'auto', caretColor: 'var(--fg)' },
  '.cm-line': { padding: '0' },
  '.cm-panels': { background: 'var(--raised)', color: 'var(--fg)', borderColor: 'var(--border)', fontSize: '0.83rem' },
  '.cm-search': { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.3rem', padding: '0.5rem 1.8rem 0.5rem 0.7rem' },
  '.cm-search br': { display: 'none' },
  '.cm-search input': { color: 'var(--fg)', background: 'var(--editor)' },
  '.cm-button': { background: 'var(--hover)', border: '1px solid var(--border)', color: 'var(--fg)' },
  '.cm-searchMatch': { background: 'var(--selected)', outline: '1px solid var(--accent)' },
  '.cm-searchMatch.cm-searchMatch-selected': { background: 'var(--accent)', color: 'var(--editor)' },
  '.cm-content ::selection': { background: 'var(--selected)' },
})

const highlight = HighlightStyle.define([
  { tag: tags.heading, color: 'var(--accent)', fontWeight: 'bold' },
  { tag: tags.strong, fontWeight: 'bold' },
  { tag: tags.emphasis, fontStyle: 'italic' },
  { tag: [tags.quote, tags.processingInstruction], color: 'var(--muted)' },
  { tag: tags.link, color: 'var(--accent)', textDecoration: 'underline' },
  { tag: tags.monospace, fontFamily: 'monospace', backgroundColor: 'var(--raised)' },
])

type Format = 'bold' | 'italic' | 'heading' | 'quote'

function format(view: EditorView, mode: Format) {
  if (mode === 'bold' || mode === 'italic') {
    const mark = mode === 'bold' ? '**' : '*'
    view.dispatch(view.state.changeByRange(({ from, to }) => ({
      changes: { from, to, insert: mark + view.state.doc.sliceString(from, to) + mark },
      range: EditorSelection.range(from + mark.length, to + mark.length),
    })), { userEvent: 'input' })
  } else {
    const { from, to } = view.state.selection.main
    const doc = view.state.doc
    const first = doc.lineAt(from).number
    const last = doc.lineAt(to > from && to === doc.lineAt(to).from ? to - 1 : to).number
    const changes = []
    for (let index = first; index <= last; index++) changes.push({ from: doc.line(index).from, insert: mode === 'heading' ? '## ' : '> ' })
    view.dispatch({ changes, userEvent: 'input' })
  }
  view.focus()
  return true
}

interface PaneProps {
  id: string
  body: string; visible: boolean; draft?: Draft; save: () => void; loadDisk: () => void; overwrite: () => void; edit: (body: string) => void
}

export function MarkdownPane({ id, body, visible, draft, save, loadDisk, overwrite, edit }: PaneProps) {
  const host = useRef<HTMLDivElement>(null)
  const view = useRef<EditorView | null>(null)
  const current = useRef({ body, edit })
  current.current = { body, edit }
  const [preview, setPreview] = useState(false)
  const fontSize = usePreferences((state) => state.fontSize)
  const lineHeight = usePreferences((state) => state.lineHeight)
  const init = useRef((doc: string) => EditorState.create({ doc, extensions: [
    markdown(), history(), search({ top: true }), phrases, syntaxHighlighting(highlight),
    EditorView.lineWrapping, editorTheme, EditorView.contentAttributes.of({ id, 'aria-label': '正文', spellcheck: 'false' }),
    Prec.high(keymap.of([
      { key: 'Mod-b', run: (editor) => format(editor, 'bold') },
      { key: 'Mod-i', run: (editor) => format(editor, 'italic') },
      ...searchKeymap, ...historyKeymap, ...defaultKeymap,
    ])),
    EditorView.updateListener.of((update) => {
      if (update.docChanged && !update.transactions.some((tr) => tr.annotation(Transaction.remote))) current.current.edit(update.state.doc.toString())
    }),
  ] }))

  useLayoutEffect(() => {
    const editor = new EditorView({ parent: host.current!, state: init.current(current.current.body) })
    view.current = editor
    return () => { view.current = null; editor.destroy() }
  }, [])
  useLayoutEffect(() => {
    const editor = view.current
    if (editor && editor.state.doc.toString() !== body.replace(/\r\n?/g, '\n')) editor.setState(init.current(body))
  }, [body])
  useEffect(() => { if (visible && !preview) view.current?.requestMeasure() }, [visible, preview, fontSize, lineHeight])

  const command = (run: (editor: EditorView) => unknown) => () => {
    if (view.current) run(view.current)
  }
  const styles = { '--editor-font-size': fontSize + 'px', '--editor-line-height': lineHeight } as CSSProperties
  return <section className="markdown-pane" aria-label="正文编辑器" hidden={!visible} style={styles}>
    <div className="editor-toolbar" role="group" aria-label="正文工具栏">
      {!preview && <>
        <button type="button" className="icon-button" title="标题" aria-label="标题" onClick={command((editor) => format(editor, 'heading'))}><Heading size={17} /></button>
        <button type="button" className="icon-button" title="粗体" aria-label="粗体" onClick={command((editor) => format(editor, 'bold'))}><Bold size={17} /></button>
        <button type="button" className="icon-button" title="斜体" aria-label="斜体" onClick={command((editor) => format(editor, 'italic'))}><Italic size={17} /></button>
        <button type="button" className="icon-button" title="引用" aria-label="引用" onClick={command((editor) => format(editor, 'quote'))}><Quote size={17} /></button>
        <span className="toolbar-divider" />
        <button type="button" className="icon-button" title="撤销" aria-label="撤销" onClick={command((editor) => { undo(editor); editor.focus() })}><Undo2 size={17} /></button>
        <button type="button" className="icon-button" title="重做" aria-label="重做" onClick={command((editor) => { redo(editor); editor.focus() })}><Redo2 size={17} /></button>
        <button type="button" className="icon-button" title="查找正文" aria-label="查找正文" onClick={command(openSearchPanel)}><Search size={17} /></button>
      </>}
      <div className="editor-toolbar-end">
        <button type="button" className="compact-button" onClick={() => setPreview(!preview)}>{preview ? <><Pencil size={15} /> 编辑正文</> : <><Eye size={15} /> 预览</>}</button>
        <button type="button" className="compact-button" title="保存正文（Ctrl / ⌘ + S）" onClick={save} disabled={!draft || draft.saving || draft.remote !== undefined}><Save size={15} /> 保存</button>
      </div>
    </div>
    {draft?.remote !== undefined && <div className="editor-notice" role="alert">
      <span>{draft.remote ? '磁盘版本已修改。自动保存已暂停，草稿仍保留。' : '磁盘文件已删除。草稿仍保留，可复制正文备份。'}</span>
      <div className="notice-actions"><button type="button" onClick={loadDisk}>{draft.remote ? '载入磁盘版本' : '丢弃草稿'}</button>
        {draft.remote && <button type="button" className="danger-button" disabled={draft.saving} onClick={overwrite}>用草稿覆盖</button>}
      </div>
    </div>}
    {draft?.error && <div className="editor-error" role="alert">{draft.error}</div>}
    <div ref={host} className="editor-host" hidden={preview} />
    {preview && visible && <div className="markdown-preview"><article>
      {body.trim() ? <Markdown skipHtml remarkPlugins={[remarkGfm]} components={{
        img: ({ alt }) => alt ? <span>{alt}</span> : null,
        a: ({ href, children }) => <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
      }}>{body}</Markdown> : <p className="muted">正文为空。</p>}
    </article></div>}
  </section>
}
