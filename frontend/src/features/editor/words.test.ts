import { expect, it } from 'vitest'
import { countWords } from './words'

it('中文逐字、英文与连续数字分组，不为 Markdown 链接地址、标记或标点计数', () => {
  expect(countWords('# 序章\n\n> 你好，**世界**！ Alice123 与 [雨夜](https://unused.example/path "忽略")。')).toBe(11)
  expect(countWords('𠀀〇 １２３４、٣٤٥ test case。\n\n。！？…')).toBe(6)
})

it('统计代码内容和图片替代文本而忽略围栏语言与图片路径', () => {
  expect(countWords('![远山](img/image.png)\n\n```javascript\nhello 123\n```')).toBe(4)
})
