import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../shared/api'
import { sample } from '../../test/resource'
import { Drafts, saveDelay } from './drafts'
import type { DocumentRef } from '../../shared/resource'
import type { Resource } from '../../shared/workbench'

const ref = { collection: 'chapters', id: 'r1' } as const
const base = sample({ body: '磁盘正文' })
const create = (write = vi.fn(async (_ref: DocumentRef, body: string, _version: string) => ({ ...base, body, version: 'v2' })), latest = vi.fn<() => Promise<Resource | null>>(async () => null)) =>
  new Drafts({ write, latest, serialize: (_ref, action) => action() })
afterEach(() => vi.useRealTimers())

describe('正文保存', () => {
  it('以最后一次输入防抖，切换文档不取消其他标签的草稿保存', async () => {
    vi.useFakeTimers()
    const write = vi.fn(async (ref: DocumentRef, body: string, _version: string) => ({ ...base, id: ref.id, body, version: 'v2' }))
    const drafts = create(write)
    drafts.setAutosave(true)
    const second = { ...ref, id: 'r2' }
    drafts.edit(ref, base, '第一份')
    await vi.advanceTimersByTimeAsync(saveDelay - 1)
    drafts.edit(ref, base, '最终正文')
    drafts.edit(second, sample({ id: second.id }), '第二个标签')
    await vi.advanceTimersByTimeAsync(saveDelay - 1)
    expect(write).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(write.mock.calls).toEqual([[ref, '最终正文', 'v1'], [second, '第二个标签', 'v1']])
    expect(drafts.get(ref)).toBeUndefined()
  })

  it('保留保存期间新增的修改，并在下一次使用确认写入的新版本', async () => {
    let finish!: (result: Resource) => void
    const writing = new Promise<Resource>((resolve) => { finish = resolve })
    const write = vi.fn(async (_ref: DocumentRef, body: string, _version: string) => ({ ...base, body, version: 'v3' })).mockReturnValueOnce(writing)
    const drafts = create(write)
    drafts.edit(ref, base, '提交的正文')
    const saved = drafts.save(ref)
    drafts.edit(ref, base, '后续修改')
    finish({ ...base, body: '提交的正文', version: 'v2' })
    await saved
    expect(drafts.get(ref)?.body).toBe('后续修改')
    await drafts.save(ref)
    expect(write.mock.calls[1]).toEqual([ref, '后续修改', 'v2'])
  })

  it('收到外部更改停止自动保存，覆盖只使用用户已确认的磁盘版本', async () => {
    vi.useFakeTimers()
    const write = vi.fn(async (_ref: DocumentRef, body: string, _version: string) => ({ ...base, body, version: 'v4' }))
    const drafts = create(write)
    drafts.setAutosave(true)
    drafts.edit(ref, base, '本地草稿')
    drafts.observe(ref, { ...base, version: 'v2', body: '外部一' })
    drafts.observe(ref, { ...base, version: 'v3', body: '外部二' })
    await vi.advanceTimersByTimeAsync(saveDelay * 2)
    await drafts.save(ref, 'v2')
    expect(write).not.toHaveBeenCalled()
    await drafts.save(ref, 'v3')
    expect(write).toHaveBeenCalledWith(ref, '本地草稿', 'v3')
  })

  it('版本冲突后发现文件被删，保留正文且禁止用旧版本重建文件', async () => {
    const write = vi.fn<(_ref: DocumentRef, body: string, version: string) => Promise<Resource>>().mockRejectedValue(new ApiError(409, '文件已修改。'))
    const drafts = create(write)
    drafts.edit(ref, base, '需要备份的草稿')
    await drafts.save(ref)
    expect(drafts.get(ref)).toMatchObject({ body: '需要备份的草稿', remote: null, saving: false })
    await drafts.save(ref)
    expect(write).toHaveBeenCalledTimes(1)
  })

  it('网络写入失败不断重试，手动重试使用保留的正文', async () => {
    vi.useFakeTimers()
    const write = vi.fn(async (_ref: DocumentRef, body: string, _version: string) => ({ ...base, body, version: 'v2' })).mockRejectedValueOnce(new ApiError(0, '本地服务已断开。'))
    const drafts = create(write)
    drafts.setAutosave(true)
    drafts.edit(ref, base, '离线草稿')
    await vi.advanceTimersByTimeAsync(saveDelay * 3)
    expect(write).toHaveBeenCalledTimes(1)
    expect(drafts.get(ref)).toMatchObject({ body: '离线草稿', error: '本地服务已断开。' })
    await drafts.save(ref)
    expect(write.mock.calls[1]).toEqual([ref, '离线草稿', 'v1'])
  })

  it('工作台本地元数据更新推进草稿底稿版本，不制造文件冲突', async () => {
    const write = vi.fn(async (_ref: DocumentRef, body: string, _version: string) => ({ ...base, body, version: 'v3' }))
    const drafts = create(write)
    const renamed = { ...base, title: '新标题', version: 'v2' }
    drafts.edit(ref, base, '并行编辑正文')
    drafts.rebase(ref, 'v1', renamed)
    drafts.observe(ref, renamed)
    await drafts.save(ref)
    expect(write).toHaveBeenCalledWith(ref, '并行编辑正文', 'v2')
  })
})
