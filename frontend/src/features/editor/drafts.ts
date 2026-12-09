import { createStore } from 'zustand/vanilla'
import { ApiError, explain } from '../../shared/api'
import { documentKey } from '../../shared/resource'
import type { DocumentRef } from '../../shared/resource'
import type { Resource } from '../../shared/workbench'

export const saveDelay = 750

export interface Draft {
  ref: DocumentRef
  body: string
  base: Resource
  remote?: Resource | null
  saving: boolean
  error?: string
}

export class Drafts {
  readonly store = createStore<Record<string, Draft>>(() => ({}))
  private readonly timers = new Map<string, ReturnType<typeof setTimeout>>()
  private autosave = false

  constructor(private readonly io: {
    write: (ref: DocumentRef, body: string, version: string) => Promise<Resource>
    latest: (ref: DocumentRef) => Promise<Resource | null>
    serialize: <T>(ref: DocumentRef, action: () => Promise<T>) => Promise<T>
  }) {}

  get = (ref: DocumentRef) => this.store.getState()[documentKey(ref)]

  private set(ref: DocumentRef, draft: Draft) {
    this.store.setState({ [documentKey(ref)]: draft })
  }

  private cancel(key: string) {
    clearTimeout(this.timers.get(key))
    this.timers.delete(key)
  }

  private schedule(draft: Draft) {
    const key = documentKey(draft.ref)
    this.cancel(key)
    if (!this.autosave || draft.saving || draft.remote !== undefined || draft.error) return
    this.timers.set(key, setTimeout(() => { void this.save(draft.ref) }, saveDelay))
  }

  setAutosave(enabled: boolean) {
    this.autosave = enabled
    if (enabled) for (const draft of Object.values(this.store.getState())) this.schedule(draft)
    else for (const key of this.timers.keys()) this.cancel(key)
  }

  edit(ref: DocumentRef, resource: Resource, body: string) {
    const previous = this.get(ref)
    const draft: Draft = previous ? { ...previous, body, error: undefined } : { ref, base: resource, body, saving: false }
    if (!draft.saving && body === draft.base.body) { this.discard(ref); return }
    this.set(ref, draft)
    this.schedule(draft)
  }

  observe(ref: DocumentRef, resource: Resource | null) {
    const draft = this.get(ref)
    if (!draft || draft.saving) return
    if (draft.remote === null && !resource || resource && draft.remote?.version === resource.version) return
    if (resource?.version === draft.base.version) {
      if (draft.remote !== undefined) {
        const next = { ...draft, remote: undefined }
        this.set(ref, next)
        this.schedule(next)
      }
      return
    }
    this.cancel(documentKey(ref))
    this.set(ref, { ...draft, remote: resource })
  }

  // Only an acknowledged write from this workbench may advance the draft's base.
  rebase(ref: DocumentRef, expectedVersion: string, saved: Resource) {
    const draft = this.get(ref)
    if (!draft || draft.saving || draft.remote !== undefined || draft.base.version !== expectedVersion) return
    if (saved.body !== draft.base.body) { this.observe(ref, saved); return }
    this.set(ref, { ...draft, base: saved })
  }

  discard(ref: DocumentRef) {
    const key = documentKey(ref)
    this.cancel(key)
    if (!this.store.getState()[key]) return
    const { [key]: _removed, ...rest } = this.store.getState()
    this.store.setState(rest, true)
  }

  save(ref: DocumentRef, overwriteVersion?: string) {
    return this.io.serialize(ref, async () => {
      const draft = this.get(ref)
      if (!draft || draft.saving) return
      const version = overwriteVersion === undefined
        ? draft.remote === undefined ? draft.base.version : undefined
        : draft.remote?.version === overwriteVersion ? overwriteVersion : undefined
      if (!version) return
      this.cancel(documentKey(ref))
      this.set(ref, { ...draft, saving: true, error: undefined })
      try {
        const saved = await this.io.write(ref, draft.body, version)
        const current = this.get(ref)
        if (!current) return
        if (current.body === draft.body || current.body === saved.body) this.discard(ref)
        else {
          const next = { ...current, base: saved, saving: false, remote: undefined, error: undefined }
          this.set(ref, next)
          this.schedule(next)
        }
      } catch (error) {
        let remote = draft.remote
        if (error instanceof ApiError && (error.status === 409 || error.status === 404)) {
          try {
            const latest = await this.io.latest(ref)
            remote = latest?.version === draft.base.version ? undefined : latest
          } catch { /* 保留草稿和原始错误，允许再次获取磁盘版本。 */ }
        }
        const current = this.get(ref)
        if (current) this.set(ref, { ...current, saving: false, remote, error: explain(error) })
      }
    })
  }
}
