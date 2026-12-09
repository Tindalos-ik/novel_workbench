import { unified } from 'unified'
import remarkParse from 'remark-parse'

const markdown = unified().use(remarkParse)
// Match the disk reader: one Han character, ASCII letter run, or decimal digit run.
const words = /[\u3007\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\u{20000}-\u{2EE5F}\u{2F800}-\u{2FA1F}\u{30000}-\u{323AF}]|[A-Za-z]+|\p{Decimal_Number}+/gu

type Node = { type: string; value?: string; alt?: string | null; children?: readonly Node[] }

function count(text: string) {
  let total = 0
  words.lastIndex = 0
  while (words.test(text)) total++
  return total
}

function inline(node: Node): string {
  switch (node.type) {
    case 'break': return ' '
    case 'html': return node.value?.startsWith('<br') ? ' ' : ''
    case 'image': case 'imageReference': return ' ' + (node.alt ?? '') + ' '
    default: return node.value ?? node.children?.map(inline).join('') ?? ''
  }
}

function block(node: Node): number {
  switch (node.type) {
    case 'heading': case 'paragraph': return count(inline(node))
    case 'code': return count(node.value ?? '')
    case 'html': {
      const template = document.createElement('template')
      template.innerHTML = node.value ?? ''
      for (const element of template.content.querySelectorAll('script, style')) element.remove()
      for (const element of template.content.querySelectorAll('br, p, div, li, tr, td')) {
        element.before(' ')
        element.after(' ')
      }
      return count(template.content.textContent ?? '')
    }
    default: return node.children?.reduce((total, child) => total + block(child), 0) ?? 0
  }
}

export const countWords = (body: string) => block(markdown.parse(body))
