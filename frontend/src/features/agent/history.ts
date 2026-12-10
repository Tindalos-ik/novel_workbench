import { useEffect, useRef, useState } from 'react'
import { explain } from '../../shared/api'
import { agent } from './api'
import type { AgentEvent, Approval } from './api'

const pageSize = 160
export function mergeEvents(a: AgentEvent[], b: AgentEvent[]) {
  if (!b.length) return a
  if (!a.length) return b
  if (a[a.length - 1].seq < b[0].seq) return [...a, ...b]
  if (b[b.length - 1].seq < a[0].seq) return [...b, ...a]
  const merged: AgentEvent[] = []
  let i = 0, j = 0
  while (i < a.length && j < b.length) {
    if (a[i].seq <= b[j].seq) {
      if (a[i].seq === b[j].seq) j++
      merged.push(a[i++])
    } else merged.push(b[j++])
  }
  while (i < a.length) merged.push(a[i++])
  while (j < b.length) merged.push(b[j++])
  return merged.length === a.length ? a : merged
}

export function updateApprovals(previous: ReadonlyMap<string, Approval>, events: AgentEvent[]) {
  let next: Map<string, Approval> | undefined
  for (const event of events) {
    if (event.kind !== 'approval.request' && event.kind !== 'approval.resolved') continue
    const key = event.data.requestId
    if (typeof key !== 'string') continue
    next ??= new Map(previous)
    if (event.kind === 'approval.request') next.set(key, { ...(event.data as unknown as Omit<Approval, 'taskId'>), taskId: event.taskId })
    else next.delete(key)
  }
  return next ?? previous
}

export function useAgentHistory(project: string, sid: string) {
  const [events, setEvents] = useState<AgentEvent[]>([])
  const [approvals, setApprovals] = useState<ReadonlyMap<string, Approval>>(() => new Map())
  const [connection, setConnection] = useState<'loading' | 'connecting' | 'live' | 'offline'>('loading')
  const [error, setError] = useState('')
  const [hasEarlier, setHasEarlier] = useState(false)
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [revision, setRevision] = useState(0)
  const earlier = useRef<AbortController | null>(null)

  useEffect(() => {
    const abort = new AbortController()
    let stream: EventSource | undefined
    let frame = 0, retry: ReturnType<typeof setTimeout> | undefined, delays = 0, cursor = 0
    let pending: AgentEvent[] = []
    setError('')
    setConnection('loading')
    setApprovals(new Map())
    function flush() {
      const batch = pending
      frame = 0; pending = []
      setEvents(all => mergeEvents(all, batch))
      setApprovals(current => updateApprovals(current, batch))
    }
    function connect() {
      if (abort.signal.aborted) return
      const source = new EventSource(agent.stream(project, sid, cursor))
      stream = source
      source.onopen = () => { delays = 0; setConnection('live'); setError('') }
      source.onerror = () => {
        source.close()
        if (abort.signal.aborted) return
        setConnection('offline')
        retry = setTimeout(connect, Math.min(8_000, 400 * 2 ** delays++))
      }
      source.onmessage = ({ data, lastEventId }) => {
        if (abort.signal.aborted) return
        try {
          const event = JSON.parse(data) as AgentEvent
          if (!Number.isSafeInteger(event?.seq) || event.sessionId !== sid || String(event.seq) !== lastEventId) throw new Error('事件格式不正确')
          if (event.seq <= cursor) return
          cursor = event.seq
          pending.push(event)
          if (!frame) frame = requestAnimationFrame(flush)
        } catch {
          source.close()
          // Do not acknowledge a frame this client could not read. The history snapshot is the recovery path.
          setConnection('offline'); setError('收到无效的会话事件，请重新读取历史。')
        }
      }
    }
    void agent.latestHistory(project, sid, pageSize, abort.signal).then(page => {
      if (abort.signal.aborted) return
      cursor = page.asOfSeq
      setEvents(page.events)
      setApprovals(new Map(page.pendingApprovals.map(request => [request.requestId, request])))
      setHasEarlier(page.hasEarlier)
      setConnection('connecting')
      connect()
    }).catch(failure => {
      if (!abort.signal.aborted) { setConnection('offline'); setError(explain(failure)) }
    })
    return () => {
      abort.abort(); earlier.current?.abort(); earlier.current = null
      stream?.close(); cancelAnimationFrame(frame); clearTimeout(retry)
    }
  }, [project, sid, revision])

  async function loadEarlier(beforeCommit: () => void) {
    const before = events[0]?.seq
    if (!hasEarlier || !before || earlier.current) return
    const request = new AbortController()
    earlier.current = request
    setError(''); setLoadingEarlier(true)
    try {
      const page = await agent.history(project, sid, { before, limit: pageSize }, request.signal)
      if (request.signal.aborted) return
      beforeCommit()
      setEvents(current => mergeEvents(current, page.events))
      setHasEarlier(page.hasEarlier)
      // Only the initial snapshot and subsequent SSE can change live approvals.
    } catch (failure) {
      if (!request.signal.aborted) setError(explain(failure))
    } finally {
      if (earlier.current === request) { earlier.current = null; setLoadingEarlier(false) }
    }
  }
  return { events, approvals, connection, error, hasEarlier, loadingEarlier, loadEarlier,
    reload: () => { setLoadingEarlier(false); setRevision(value => value + 1) } }
}
