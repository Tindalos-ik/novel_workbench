import { expect, it } from 'vitest'
import { readFileChange } from './sync'

it('普通文件只刷新它的集合，项目事件能单独标记', () => {
  expect(readFileChange('{"collections":["corpus","corpus"],"project":false}')).toEqual({ collections: ['corpus'], project: false })
  expect(readFileChange('{"collections":[],"project":true}')).toEqual({ collections: [], project: true })
})

it('旧负载和未知格式回退为全量刷新，不悄悄漏掉资源', () => {
  for (const payload of ['{}', 'changed', '{"collections":["future"],"project":false}']) expect(readFileChange(payload)).toBeNull()
})
