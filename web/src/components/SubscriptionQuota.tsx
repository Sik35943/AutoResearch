import { useEffect, useRef, useState } from 'react'
import { ChevronDown, Gauge, RefreshCw } from 'lucide-react'
import { api } from '../api'
import type { Limits } from '../types'
import './subscription.css'

type QuotaWindow = {
  name: 'primary' | 'secondary'
  remaining: number
  minutes: number | null
  resets_at: number | null
}
type Snapshot = {
  subscription: boolean
  remaining?: number | null
  windows?: QuotaWindow[]
  groups?: Record<string, number>
}
const interval = 120_000
const percent = (value: number) => Number(value.toFixed(2)) + '%'
const resetTime = (epoch: number) =>
  new Date(epoch * 1000).toLocaleString('zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
function label(window: QuotaWindow) {
  const n = window.minutes
  if (!n) return window.name === 'primary' ? '主额度' : '次额度'
  if (n % 1440 === 0) return n / 1440 + ' 天'
  if (n % 60 === 0) return n / 60 + ' 小时'
  return n + ' 分钟'
}

const pools = [
  { id: 'gemini', name: 'Gemini' },
  { id: '3p', name: 'Claude/GPT' },
] as const

export default function SubscriptionQuota({ limits }: { limits: Limits }) {
  return (
    <>
      <QuotaBadge backend="codex_cli" reserve={limits.codex_reserve_percent} />
      <QuotaBadge backend="agy_cli" reserve={limits.agy_reserve_percent ?? 0} />
    </>
  )
}

function QuotaBadge({ backend, reserve }: { backend: 'codex_cli' | 'agy_cli'; reserve: number }) {
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const [busy, setBusy] = useState(true)
  const [updated, setUpdated] = useState<Date>()
  const [revision, refresh] = useState(0)
  const panel = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let last = 0
    let pending = false
    async function read() {
      if (pending || document.hidden || Date.now() - last < interval) return
      pending = true
      setBusy(true)
      try {
        const data = await api<Snapshot>('/api/system/subscription?backend=' + backend, { signal })
        if (!signal.aborted) setSnapshot(data)
      } catch {
        if (!signal.aborted) setSnapshot(undefined)
      } finally {
        pending = false
        last = Date.now()
        if (!signal.aborted) {
          setUpdated(new Date(last))
          setBusy(false)
        }
      }
    }
    void read()
    const timer = window.setInterval(read, 15_000)
    document.addEventListener('visibilitychange', read)
    return () => {
      controller.abort()
      clearInterval(timer)
      document.removeEventListener('visibilitychange', read)
    }
  }, [backend, revision])

  const codex = backend === 'codex_cli'
  const provider = codex ? 'Codex' : 'AGY'
  const apiMode = snapshot?.subscription === false
  const remaining = snapshot?.remaining
  const groups = pools.map(({ id, name }) => ({ id, name, value: snapshot?.groups?.[id] }))
  const values = codex ? [remaining] : groups.map(({ value }) => value)
  const available = values.some((value) => value != null)
  const low = values.some((value) => value != null && value <= reserve)
  return (
    <details
      ref={panel}
      className="subscription-quota"
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false
      }}
      onKeyDown={(e) => {
        if (e.key === 'Escape' && panel.current) {
          panel.current.open = false
          panel.current.querySelector('summary')?.focus()
        }
      }}
    >
      <summary
        className={'ar-btn ' + (low ? 'low' : available ? 'ready' : '')}
        title={provider + ' 订阅剩余额度，点击查看详情'}
      >
        <Gauge size={15} />
        <strong>{provider}</strong>
        {apiMode ? (
          'API 模式'
        ) : !available ? (
          busy ? (
            '读取中…'
          ) : (
            '额度未知'
          )
        ) : codex && remaining != null ? (
          <b>剩余 {percent(remaining)}</b>
        ) : (
          groups.map(({ id, name, value }) => (
            <span className="quota-pool" key={id}>
              {name} <b>{value == null ? '未知' : percent(value)}</b>
            </span>
          ))
        )}
        <ChevronDown size={12} />
      </summary>
      <section className="quota-panel" tabIndex={-1}>
        <header>
          <strong>{codex ? 'Codex' : 'AGY · Antigravity'} 订阅额度</strong>
          <button
            type="button"
            aria-label={'刷新 ' + provider + ' 额度'}
            aria-disabled={busy}
            onClick={() => !busy && refresh((v) => v + 1)}
          >
            <RefreshCw size={13} className={busy ? 'animate-spin' : ''} />
            {busy ? '刷新中' : '刷新'}
          </button>
        </header>
        {snapshot?.windows?.map((window) => (
          <div className="quota-window" key={window.name}>
            <div>
              <span>{label(window)}</span>
              <b>剩余 {percent(window.remaining)}</b>
            </div>
            <progress max={100} value={window.remaining} aria-label={label(window) + '剩余额度'} />
            {window.resets_at && <small>{resetTime(window.resets_at)} 重置</small>}
          </div>
        ))}
        {!codex &&
          available &&
          groups.map(({ id, name, value }) => (
            <div className="quota-window" key={id}>
              <div>
                <span>{name}</span>
                <b>{value == null ? '额度未知' : '剩余 ' + percent(value)}</b>
              </div>
              {value != null && (
                <progress max={100} value={value} aria-label={name + ' 剩余额度'} />
              )}
            </div>
          ))}
        {apiMode ? (
          <p>该后端使用 API 密钥，无法读取订阅额度。</p>
        ) : !available ? (
          <p>{busy ? '正在读取订阅额度…' : '未能读取订阅额度，请检查 CLI 登录后刷新。'}</p>
        ) : (
          <p>
            {codex && (snapshot?.windows?.length ?? 0) > 1 && '顶栏显示各窗口中较低的剩余比例。'}
            {reserve ? '本项目预留 ' + reserve + '%。' : '本项目未设置额度预留。'}
            {low &&
              reserve > 0 &&
              (codex ? '已到预留线。' : '部分额度已到预留线，按实际调用的模型组检查。')}
          </p>
        )}
        {updated && (
          <small>
            上次查询 {updated.toLocaleTimeString('zh-CN', { hour12: false })} · 约每 2 分钟刷新
          </small>
        )}
      </section>
    </details>
  )
}
