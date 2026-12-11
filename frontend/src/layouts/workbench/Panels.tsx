import { FolderOpen, PanelLeftClose, PanelRightClose } from 'lucide-react'
import type { KeyboardEvent, PointerEvent } from 'react'
import { kindLabel } from '../../shared/resource'
import type { Project, Resource } from '../../shared/workbench'

export function ResizeHandle({ side, value, update }: { side: 'left' | 'right'; value: number; update: (value: number) => void }) {
  const min = 180, max = 450
  const direction = side === 'left' ? 1 : -1
  const set = (size: number) => update(Math.max(min, Math.min(max, size)))
  function start(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return
    const target = event.currentTarget
    const x = event.clientX
    target.setPointerCapture(event.pointerId)
    const move = (e: globalThis.PointerEvent) => set(value + (e.clientX - x) * direction)
    const stop = () => { target.removeEventListener('pointermove', move); target.removeEventListener('lostpointercapture', stop) }
    target.addEventListener('pointermove', move)
    target.addEventListener('lostpointercapture', stop)
  }
  function key(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault(); set(value + (event.key === 'ArrowRight' ? 12 : -12) * direction)
    } else if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault(); set(event.key === 'Home' ? min : max)
    }
  }
  return <div tabIndex={0} className="panel-resize" role="separator" aria-label={side === 'left' ? '调整资源侧边栏宽度' : '调整文档属性栏宽度'}
    aria-orientation="vertical" aria-valuemin={min} aria-valuemax={max} aria-valuenow={value} onKeyDown={key} onPointerDown={start} />
}

export function PanelHeading({ title, side, close }: { title: string; side: 'left' | 'right'; close: () => void }) {
  const Icon = side === 'left' ? PanelLeftClose : PanelRightClose
  return <div className="panel-heading"><h2>{title}</h2><button className="icon-button" type="button" title={'折叠' + title} aria-label={'折叠' + title} onClick={close}><Icon size={17} /></button></div>
}

const formatTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })

export function Inspector({ resource, parent, words, close }: { resource: Resource; parent?: Resource; words: number; close: () => void }) {
  return <>
    <PanelHeading side="right" title="文档属性" close={close} />
    <div className="inspector-scroll"><dl>
      <dt>类型</dt><dd>{kindLabel[resource.kind]}</dd>
      <dt>字数</dt><dd>{words}</dd>
      {parent && <><dt>上级资源</dt><dd>{parent.title}</dd></>}
      <dt>文件路径</dt><dd><code>{resource.path}</code></dd>
      <dt>标签</dt><dd>{resource.tags.length ? resource.tags.join('、') : '无标签'}</dd>
      <dt>创建时间</dt><dd>{formatTime.format(new Date(resource.created_at))}</dd>
      <dt>磁盘更新时间</dt><dd>{formatTime.format(new Date(resource.updated_at))}</dd>
    </dl></div>
  </>
}

export function StatusBar({ project, active, words, saveState, connection }: {
  project: Project; active: Resource | null; words: number; saveState?: string; connection: 'connecting' | 'connected' | 'offline'
}) {
  const disk = { connecting: '正在连接文件监听', connected: '文件监听已连接', offline: '文件监听断开，正在重连' }
  return <footer className="status-bar">
    <span className="status-project" title={project.path}><FolderOpen size={14} />{project.title}</span>
    <span className={'disk-state ' + connection}>{disk[connection]}</span>
    <span className="status-doc">{active && <>{kindLabel[active.kind]}<span>{words} 字</span></>}</span>
    {saveState && <span role="status">{saveState}</span>}
  </footer>
}
