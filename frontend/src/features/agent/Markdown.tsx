import { memo } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import { agent } from './api'
import type { ResourceRef } from './api'
import type { Collection } from '../../shared/workbench'
import 'katex/dist/katex.min.css'

const remark = [remarkGfm, remarkMath]
const rehype: NonNullable<React.ComponentProps<typeof Markdown>['rehypePlugins']> = [[rehypeKatex, { trust: false, maxExpand: 100, maxSize: 20 }]]
const stable = /^[a-f0-9]{32}$/

export function workspaceReference(href: string, cwd: string): (ResourceRef & { path: string }) | undefined {
  let path: string
  try { path = decodeURIComponent(href.replace(/#L\d+(?:-L?\d+)?$/i, '')) } catch { return }
  if (path.startsWith('file://')) {
    path = path.slice(7)
    if (!path.startsWith('/')) return
  }
  path = path.replaceAll('\\', '/').replace(/^\/(?=[a-z]:\/)/i, '')
  const root = cwd.replaceAll('\\', '/').replace(/\/+$/, '')
  const caseIndependent = /^[a-z]:\//i.test(root)
  const comparable = caseIndependent ? path.toLowerCase() : path
  const prefix = `${caseIndependent ? root.toLowerCase() : root}/`
  if (comparable.startsWith(prefix)) path = path.slice(root.length + 1)
  else path = path.replace(/^\.\//, '')
  if (path.startsWith('/') || /[:?#\0]/.test(path)) return
  if (caseIndependent) path = path.toLowerCase()
  const parts = path.split('/')
  if (parts.some(part => !part || part === '.' || part === '..')) return
  let collection: Collection, id: string
  const leaf = parts.at(-1)!
  if (parts[0] === 'chapters' && parts.length === 3 && stable.test(parts[1])) {
    collection = leaf === 'volume.json' ? 'volumes' : 'chapters'
    id = collection === 'volumes' ? parts[1] : leaf.endsWith('.md') ? leaf.slice(0, -3) : ''
  } else if (parts[0] === 'outlines' && parts.length === 3 && ['book', 'volume', 'chapter'].includes(parts[1]) && leaf.endsWith('.md')) {
    collection = 'outlines'; id = leaf.slice(0, -3)
  } else if (parts.length === 2 && leaf.endsWith('.md') && (parts[0] === 'worldbuilding' || parts[0] === 'characters' || parts[0] === 'timelines' || parts[0] === 'foreshadowing' || parts[0] === 'corpus')) {
    collection = parts[0]; id = leaf.slice(0, -3)
  } else if (parts.length === 2 && parts[0] === 'timelines' && leaf.endsWith('.json')) {
    collection = 'timelines'; id = leaf.slice(0, -5)
  } else return
  if (stable.test(id)) return { collection, id, path }
}

export const AgentMarkdown = memo(function AgentMarkdown({ text, project, cwd, open, error }: {
  text: string; project: string; cwd: string; open: (ref: ResourceRef) => void; error: (failure: unknown) => void
}) {
  return <div className="agent-markdown"><Markdown skipHtml remarkPlugins={remark} rehypePlugins={rehype}
    urlTransform={(url, key) => key === 'href' && (/^https?:\/\//i.test(url) || workspaceReference(url, cwd)) ? url : ''}
    components={{
      img: ({ alt }) => alt ? <span>{alt}</span> : null,
      a: ({ href, children }) => {
        const ref = href && workspaceReference(href, cwd)
        if (ref) return <button type="button" className="agent-link" title={ref.path} onClick={() => {
          void agent.resource(project, ref.collection, ref.id).then(resource => {
            if (workspaceReference(resource.path, cwd)?.path !== ref.path) throw new Error('此链接不是当前项目中该资源的受管路径。')
            open(ref)
          }).catch(error)
        }}>{children}</button>
        if (href && /^https?:\/\//i.test(href)) return <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
        return <span>{children}</span>
      },
    }}>{text}</Markdown></div>
})
