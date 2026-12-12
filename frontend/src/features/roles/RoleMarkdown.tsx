import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

const plugins = [remarkGfm]
export function RoleMarkdown({ text }: { text: string }) {
  return <div className="role-markdown agent-markdown">
    {text.trim() ? <Markdown skipHtml remarkPlugins={plugins} urlTransform={url => /^https?:\/\//i.test(url) ? url : ''} components={{
      img: ({ alt }) => alt ? <span>{alt}</span> : null,
      a: ({ href, children }) => href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>,
    }}>{text}</Markdown> : <p className="muted">内容为空。</p>}
  </div>
}
