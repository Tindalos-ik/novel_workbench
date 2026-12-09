import { useEffect, useMemo, useState } from 'react'
import { useQueries, useQueryClient } from '@tanstack/react-query'
import type { QueryClient } from '@tanstack/react-query'
import { ApiError, collections, resourceApi } from '../../shared/api'
import { documentKey } from '../../shared/resource'
import type { DocumentRef } from '../../shared/resource'
import type { Collection, Resource } from '../../shared/workbench'
import { Drafts } from '../../features/editor/drafts'
import { readFileChange, recentProjectsKey } from './sync'

const projectKey = (id: string) => ['resources', id] as const
const collectionKey = (id: string, collection: Collection) => [...projectKey(id), collection] as const
const empty: Resource[] = []

function projectData(client: QueryClient, project: string) {
  const queue = new Map<string, Promise<unknown>>()
  const key = (collection: Collection) => collectionKey(project, collection)
  const list = (collection: Collection) => client.getQueryData<Resource[]>(key(collection)) ?? empty
  const find = ({ collection, id }: DocumentRef) => list(collection).find((item) => item.id === id)
  const invalidate = (collection?: Collection) => client.invalidateQueries({ queryKey: collection ? key(collection) : projectKey(project) })

  function serialize<T>(ref: DocumentRef, action: () => Promise<T>) {
    const id = documentKey(ref)
    const pending = (queue.get(id) ?? Promise.resolve()).then(action, action)
    queue.set(id, pending)
    const clear = () => { if (queue.get(id) === pending) queue.delete(id) }
    void pending.then(clear, clear)
    return pending
  }

  async function publish(collection: Collection, id: string, item: Resource | null) {
    const queryKey = key(collection)
    await client.cancelQueries({ queryKey })
    client.setQueryData<Resource[]>(queryKey, (items) => {
      if (!items) return item ? [item] : undefined
      const index = items.findIndex((entry) => entry.id === id)
      if (!item) return index < 0 ? items : items.filter((entry) => entry.id !== id)
      if (index < 0) return [...items, item]
      const result = items.slice()
      result[index] = item
      return result
    })
    void invalidate(collection)
  }

  async function latest(ref: DocumentRef) {
    let item: Resource | null
    try { item = await resourceApi.get(project, ref.collection, ref.id) }
    catch (error) {
      if (!(error instanceof ApiError) || error.status !== 404) throw error
      // A missing project also returns 404. Only a successful list can
      // establish that just this document was removed.
      item = (await resourceApi.list(project, ref.collection)).find((entry) => entry.id === ref.id) ?? null
    }
    await publish(ref.collection, ref.id, item)
    return item
  }

  const drafts = new Drafts({ latest, serialize, write: (ref, body, version) => patch(ref, { body }, version) })

  async function patch(ref: DocumentRef, fields: Partial<Resource>, version: string) {
    const { collection, id } = ref
    try {
      const resource = await resourceApi.update(project, collection, id, { ...fields, version })
      drafts.rebase(ref, version, resource)
      await publish(collection, id, resource)
      return resource
    } catch (error) { void invalidate(collection); throw error }
  }

  function update(collection: Collection, id: string, fields: Partial<Resource>) {
    const ref = { collection, id }
    return serialize(ref, async () => patch(ref, fields, fields.version ?? (find(ref) ?? await resourceApi.get(project, collection, id)).version))
  }

  return {
    drafts, update, invalidate, find,
    create: async (collection: Collection, fields: Partial<Resource>) => {
      const resource = await resourceApi.create(project, collection, fields)
      await publish(collection, resource.id, resource)
      return resource
    },
    remove: (collection: Collection, resource: Resource) => serialize({ collection, id: resource.id }, async () => {
      const ref = { collection, id: resource.id }
      if (drafts.get(ref)?.saving) throw new Error('正在保存正文，请稍后再删除。')
      try { await resourceApi.remove(project, collection, resource) }
      catch (error) { void invalidate(collection); throw error }
      drafts.discard(ref)
      await publish(collection, resource.id, null)
    }),
  }
}

export function useProjectData(project: string) {
  const client = useQueryClient()
  const session = useMemo(() => projectData(client, project), [client, project])
  const queries = useQueries({ queries: collections.map((collection) => ({
    queryKey: collectionKey(project, collection),
    queryFn: ({ signal }: { signal: AbortSignal }) => resourceApi.list(project, collection, signal),
  })) })
  const results = Object.fromEntries(collections.map((collection, index) => [collection, queries[index]])) as Record<Collection, (typeof queries)[number]>
  const resources = Object.fromEntries(collections.map((collection) => [collection, results[collection].data ?? empty])) as Record<Collection, Resource[]>
  const [connection, setConnection] = useState<'connecting' | 'connected' | 'offline'>('connecting')

  useEffect(() => {
    const source = new EventSource(resourceApi.events(project))
    const refreshProject = () => { void client.invalidateQueries({ queryKey: recentProjectsKey }) }
    source.onopen = () => { setConnection('connected'); void session.invalidate(); refreshProject() }
    source.onerror = () => setConnection('offline')
    source.onmessage = (event) => {
      const change = readFileChange(event.data)
      if (!change) { void session.invalidate(); refreshProject(); return }
      for (const collection of change.collections) void session.invalidate(collection)
      if (change.project) refreshProject()
    }
    return () => source.close()
  }, [client, project, session])

  return { ...session, resources, results, connection }
}
