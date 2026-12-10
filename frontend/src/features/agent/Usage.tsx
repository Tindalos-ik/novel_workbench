import type { ContextUsage, Tokens, Usage } from './timeline'

const unavailable = '不可用'
const number = new Intl.NumberFormat()
const labels = { input: '输入', output: '输出', cacheRead: '缓存读取', cacheWrite: '缓存写入', total: '合计' } as const
const keys = Object.keys(labels) as (keyof Tokens)[]
const format = (value: number | undefined) => typeof value === 'number' && Number.isFinite(value) ? number.format(value) : unavailable

export function TokenCounts({ title, values }: { title: string; values?: Tokens }) {
  return <div><strong>{title}</strong>{values && keys.some(key => values[key] !== undefined)
    ? <dl className="agent-facts">{keys.map(key => <div key={key}><dt>{labels[key]}</dt><dd>{format(values[key])}</dd></div>)}</dl>
    : <p className="muted">{unavailable}</p>}</div>
}

export function AgentUsage({ context, usage }: { context?: ContextUsage; usage?: Usage }) {
  const used = context?.usedTokens, max = context?.maxTokens
  const known = typeof used === 'number' && Number.isFinite(used) && typeof max === 'number' && Number.isFinite(max) && max > 0
  const percent = known ? used / max * 100 : undefined
  const cost = usage?.cost
  return <details className="agent-usage"><summary>上下文 {percent === undefined ? unavailable : `${number.format(percent)}%${context?.estimated === true ? '（估算）' : ''}`}</summary>
    <section className="agent-usage-body" aria-label="上下文与用量">
      <div><strong>上下文窗口</strong><dl className="agent-facts"><dt>已用</dt><dd>{format(used)}</dd><dt>窗口</dt><dd>{format(max)}</dd>
        <dt>口径</dt><dd>{context?.estimated === true ? 'Provider 估算' : context?.estimated === false ? 'Provider 报告' : '未标明'}</dd></dl>
        {known && <meter aria-label="上下文占用" value={Math.max(0, Math.min(used, max))} min={0} max={max} />}</div>
      <TokenCounts title="最近一轮 Token" values={usage?.turn} />
      <TokenCounts title="会话累计 Token" values={usage?.session} />
      <div><strong>费用</strong><p>{cost ? `${format(cost.amount)} ${cost.currency} · ${cost.scope === 'turn' ? '单轮' : '会话累计'}${cost.estimated ? ' · 估算，非账单' : ''}` : unavailable}</p></div>
      <div><strong>真实速率额度</strong>{usage?.rateLimits?.length ? <ul>{usage.rateLimits.map((limit, i) => <li key={i}>{limit.label ?? '额度窗口'} · 已用 {limit.usedPercent === undefined ? unavailable : `${format(limit.usedPercent)}%`} · 重置 {limit.resetsAt ? new Date(limit.resetsAt).toLocaleString() : unavailable}</li>)}</ul> : <p>{unavailable}</p>}</div>
    </section>
  </details>
}
