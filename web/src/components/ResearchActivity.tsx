import { useEffect, useState } from 'react'
import {
  Activity,
  Check,
  ChevronDown,
  CircleAlert,
  Dot,
  GitBranch,
  LoaderCircle,
  MessagesSquare,
} from 'lucide-react'
import type { Project, TokenUsage } from '../types'
import { api } from '../api'
import Markdown from './Markdown'
import './activity.css'

const roles: Record<string, string> = {
  literature: '文献调研',
  organizer: '成果整理',
  director: '研究指导',
  scope_lead: '方向负责人',
  explorer: '探索',
  critic: '独立评审',
  harvester: '成果回收',
  synthesizer: '综合',
  manuscript: '论文写作',
}
type Update = {
  seq: number
  timestamp: string
  state: 'running' | 'done' | 'failed' | 'note'
  summary: string
  kind: string
  agents?: Record<string, string>
}
type Entry = {
  updates?: Update[]
  agents?: Record<string, string>
  commentary?: string
  last_update?: string
  delegated?: boolean
  briefs?: { id: string; title: string; summary: string }[]
  kind: 'call' | 'milestone'
  seq: number
  timestamp: string
  task: string
  report: string
  role?: string
  branch_id: string | null
  model?: string
  backend?: string
  effort?: string
  status?: string
  duration?: number
  phase?: string
  error: boolean
  usage?: { total: number; input: number | null; output: number | null } | null
}
export type ActivityPage = {
  items: Entry[]
  active?: Entry[]
  before: number | null
  usage: TokenUsage
}
const pageItems = (page?: ActivityPage) => [...(page?.items ?? []), ...(page?.active ?? [])]
const distinctEntries = (rows: Entry[]) =>
  Array.from(new Map(rows.map((row) => [row.seq, row])).values())
const format = (n: number) => n.toLocaleString('zh-CN')
const stamp = (date: string) =>
  new Date(date).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
export function tokens(u?: TokenUsage) {
  if (!u || !u.calls) return '0 Token'
  if (!u.reported) return 'Token 未报告'
  return (u.reported < u.calls ? '已知 ' : '') + format(u.total) + ' Token'
}
function Duration({ item }: { item: Entry }) {
  const [now, tick] = useState(Date.now())
  useEffect(() => {
    if (item.status !== 'active') return
    const t = setInterval(() => tick(Date.now()), 1000)
    return () => clearInterval(t)
  }, [item.status])
  const s =
    item.duration ??
    (item.status === 'active' ? Math.max(0, (now - Date.parse(item.timestamp)) / 1000) : null)
  if (s == null) return null
  return (
    <span>
      {s < 60
        ? Number(s.toFixed(1)) + ' 秒'
        : Math.floor(s / 60) + ' 分 ' + Math.floor(s % 60) + ' 秒'}
    </span>
  )
}
function LastUpdate({ item }: { item: Entry }) {
  const [now, tick] = useState(Date.now)
  useEffect(() => {
    const timer = setInterval(() => tick(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  const age = Math.max(0, Math.floor((now - Date.parse(item.last_update || item.timestamp)) / 1000))
  return (
    <span className={age >= 300 ? 'act-quiet' : ''}>
      {age >= 300
        ? Math.floor(age / 60) + ' 分钟没有公开更新，任务可能仍在运行'
        : age < 3
          ? '刚刚更新'
          : (age < 60 ? age + ' 秒' : Math.floor(age / 60) + ' 分钟') + '前更新'}
    </span>
  )
}

function LiveUpdates({ item, active }: { item: Entry; active: boolean }) {
  const [expanded, setExpanded] = useState(false)
  const updates = item.updates ?? []
  const agents = Object.entries(item.agents ?? {})
  if (!active && !updates.length) return null
  const rows =
    active && item.commentary
      ? updates.filter((u) => u.kind !== 'agent_message' || u.summary !== item.commentary)
      : updates
  const visible = expanded ? rows : active ? rows.slice(0, 3) : []
  return (
    <div className="act-updates">
      {active && (
        <div className="act-progress-head">
          <LoaderCircle size={14} className="animate-spin" />
          <b>{updates.length ? '实时动态' : item.phase}</b>
          <LastUpdate item={item} />
        </div>
      )}
      {active && item.commentary && <p className="act-comment">{item.commentary}</p>}
      {agents.length > 0 && (active || expanded) && (
        <div className="act-agents">
          {agents.map(([id, status]) => (
            <span key={id}>
              子代理 {id} · {status}
            </span>
          ))}
        </div>
      )}
      {visible.map((u) => {
        const live = active && u.seq === updates[0]?.seq && u.state === 'running'
        const Icon = live
          ? LoaderCircle
          : u.state === 'done'
            ? Check
            : u.state === 'failed'
              ? CircleAlert
              : Dot
        return (
          <div
            key={u.seq}
            className={
              'act-update ' + (live ? 'running' : u.state === 'running' ? 'past' : u.state)
            }
          >
            <time title={stamp(u.timestamp)}>{stamp(u.timestamp).slice(-8)}</time>
            <Icon size={14} className={live ? 'animate-spin' : ''} />
            <span>
              {u.state === 'failed'
                ? '未成功 · '
                : u.state === 'running' && !live
                  ? '已开始 · '
                  : ''}
              {u.summary}
              {Object.keys(u.agents ?? {}).map((id) => ' · 子代理 ' + id)}
            </span>
          </div>
        )
      })}
      {rows.length > (active ? 3 : 0) && (
        <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          <ChevronDown size={14} />
          {expanded ? '收起记录' : '查看最近 ' + rows.length + ' 条记录'}
        </button>
      )}
    </div>
  )
}

export function CurrentWork({
  page,
  open,
  running,
}: {
  page?: ActivityPage
  open: (seq: number) => void
  running: boolean
}) {
  const items = pageItems(page).filter((e) => e.kind === 'call' && e.status === 'active')
  if (!items?.length || !running) return null
  return (
    <div className="concurrent-work">
      {items.map((item) => (
        <button
          type="button"
          className="current-work"
          key={item.seq}
          onClick={() => open(item.seq)}
        >
          <LoaderCircle className="animate-spin" size={15} />
          <b>{roles[item.role!] || item.role}</b>
          {item.branch_id && <code>{item.branch_id}</code>}
          <span>{item.model}</span>
          <strong>{item.task}</strong>
          <span className="current-phase" title={item.phase}>
            {item.phase}
          </span>
          <Duration item={item} />
        </button>
      ))}
    </div>
  )
}

function Timeline({
  project,
  first,
  revision,
  select,
  filter,
  running,
}: {
  project: Project
  first?: ActivityPage
  revision: number
  select: (s: string) => void
  filter: string
  running: boolean
}) {
  const [older, setOlder] = useState<Entry[]>([])
  const [cursor, setCursor] = useState<number | null>()
  const [head, setHead] = useState<ActivityPage>()
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const url =
    '/api/projects/' + project.project_id + '/activity?' + (filter ? 'role=' + filter : '')
  const latest = filter ? head : first
  const before = cursor === undefined ? latest?.before : cursor
  const livePage = pageItems(latest)
  // A slow branch can finish or be interrupted after the user loaded its page.
  // When it drops out of the pinned calls, refresh that range for its final status.
  const unpinned = older.find(
    (row) => row.status === 'active' && !livePage.some((item) => item.seq === row.seq),
  )?.seq
  useEffect(() => {
    if (!unpinned) return
    const controller = new AbortController()
    api<ActivityPage>(url + '&before=' + (unpinned + 1), { signal: controller.signal })
      .then((page) => {
        const updates = new Map(page.items.map((item) => [item.seq, item]))
        setOlder((old) => old.map((row) => updates.get(row.seq) ?? row))
      })
      .catch((e) => {
        if (!controller.signal.aborted) setErr(String(e))
      })
    return () => controller.abort()
  }, [url, unpinned])
  useEffect(() => {
    if (!filter) return
    const controller = new AbortController()
    api<ActivityPage>(url, { signal: controller.signal })
      .then(setHead)
      .catch((e) => {
        if (!controller.signal.aborted) setErr(String(e))
      })
    return () => controller.abort()
  }, [url, filter, revision])
  async function more() {
    if (!before || busy) return
    setBusy(true)
    setErr('')
    try {
      const page = await api<ActivityPage>(url + '&before=' + before)
      setOlder((old) => distinctEntries([...old, ...(latest?.items ?? []), ...page.items]))
      setCursor(page.before)
    } catch (e) {
      setErr(String(e))
    } finally {
      setBusy(false)
    }
  }
  const entries = distinctEntries([...older, ...livePage]).sort(
    (a, b) => Number(b.status === 'active') - Number(a.status === 'active') || b.seq - a.seq,
  )
  return (
    <>
      {!latest && !err && <p>正在读取项目历史…</p>}
      {latest && !entries.length && (
        <div className="activity-empty">
          <MessagesSquare size={28} />
          {filter ? '这个角色还没有调用记录。' : '研究启动后，这里会显示每次调用的进展和报告。'}
        </div>
      )}
      <div className="timeline">
        {entries.map((item) => {
          if (item.kind === 'milestone')
            return (
              <div key={item.seq} className={'act-event' + (item.error ? ' failed' : '')}>
                <time>{stamp(item.timestamp)}</time>
                <b>{item.task}</b>
                {item.branch_id && (
                  <button onClick={() => select(item.branch_id!)}>{item.branch_id}</button>
                )}
                {item.report && <span>{item.report}</span>}
              </div>
            )
          const active = item.status === 'active' && running
          const status = active
            ? '进行中'
            : item.status === 'done'
              ? '已回复'
              : item.error
                ? '未完成'
                : '已中断'
          return (
            <article
              id={'activity-' + item.seq}
              className={'act-call ' + (active ? 'live' : item.error ? 'failed' : '')}
              key={item.seq}
            >
              <div className="act-meta">
                <b>{roles[item.role!] || item.role}</b>
                <span>
                  {item.model} {item.effort && '· ' + item.effort}
                </span>
                <em>{status}</em>
                <time>{stamp(item.timestamp)}</time>
              </div>
              <h3>{item.task}</h3>
              {!!item.briefs?.length && (
                <details className="act-briefs">
                  <summary>本轮提交给研究指导的分支摘要（{item.briefs.length}）</summary>
                  {item.briefs.map((b) => (
                    <div key={b.id}>
                      <button onClick={() => select(b.id)}>
                        {b.id} · {b.title}
                      </button>
                      <p>{b.summary}</p>
                    </div>
                  ))}
                </details>
              )}
              {item.error && !item.report && (
                <p className="act-error">本次调用未返回可用的完整结果。请查看对应的暂停记录。</p>
              )}
              <LiveUpdates item={item} active={active} />
              {item.report &&
                (item.error ? (
                  <p className="act-error">{item.report}</p>
                ) : item.report.length > 550 ? (
                  <details>
                    <summary>
                      {item.report.replaceAll('**', '').slice(0, 120)}… <b>查看完整回复</b>
                    </summary>
                    <Markdown projectId={project.project_id}>{item.report}</Markdown>
                  </details>
                ) : (
                  <Markdown projectId={project.project_id}>{item.report}</Markdown>
                ))}
              <div className="act-stats">
                {item.branch_id && (
                  <button onClick={() => select(item.branch_id!)}>
                    <GitBranch size={13} />
                    {item.branch_id}
                  </button>
                )}
                {item.backend && <span>{item.backend}</span>}
                {item.delegated && <span>原生子代理协作</span>}
                {(running || item.duration != null) && <Duration item={item} />}
                {item.usage ? (
                  <>
                    <b>{format(item.usage.total)} Token</b>
                    {item.usage.input != null && <span>输入 {format(item.usage.input)}</span>}
                    {item.usage.output != null && <span>输出 {format(item.usage.output)}</span>}
                  </>
                ) : (
                  <span>{active ? '等待用量回报' : 'Token 未报告'}</span>
                )}
              </div>
            </article>
          )
        })}
      </div>
      {err && <div className="ar-error">{err}</div>}
      {before && (
        <button className="ar-btn earlier" disabled={busy} onClick={more}>
          <ChevronDown size={14} />
          {busy ? '正在加载…' : '加载更早记录'}
        </button>
      )}
    </>
  )
}

export default function ResearchActivity({
  focus,
  project,
  page,
  revision,
  select,
  running,
}: {
  focus?: number
  project: Project
  page?: ActivityPage
  revision: number
  select: (id: string) => void
  running: boolean
}) {
  const [filter, setFilter] = useState('')
  useEffect(() => {
    if (focus) document.getElementById('activity-' + focus)?.scrollIntoView({ block: 'nearest' })
  }, [focus])
  const u = page?.usage ?? project.usage
  return (
    <div className="activity-pane">
      <div className="activity-inner">
        <div className="act-title">
          <h2>
            <Activity size={19} />
            研究动态
          </h2>
          <select
            aria-label="按角色筛选"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          >
            <option value="">所有角色与项目事件</option>
            {Object.entries(roles).map(([k, v]) => (
              <option value={k} key={k}>
                {v}
              </option>
            ))}
          </select>
        </div>
        <div className="act-overview">
          <div>
            <strong>{tokens(u)}</strong> · 累计 {u?.calls ?? 0} 次模型调用
          </div>
          <p>
            按项目内各模型返回的用量统计，含工具往返和失败调用。
            {u && u.reported < u.calls
              ? '其中 ' + (u.calls - u.reported) + ' 次尚无用量，不计入总数。'
              : ''}
            不含建项前的提示词对话。
          </p>
          <details>
            <summary>原始研究任务 · {project.problem.title}</summary>
            <Markdown projectId={project.project_id}>{project.problem.statement}</Markdown>
            {project.problem.success_criteria.map((s, i) => (
              <p key={i}>· {s}</p>
            ))}
          </details>
        </div>
        <p className="act-caption">
          进行中的调用置顶 · 动态来自后端公开事件。没有新消息时，工具或模型可能仍在运行。
        </p>
        <Timeline
          key={filter}
          filter={filter}
          project={project}
          first={page}
          revision={revision}
          select={select}
          running={running}
        />
      </div>
    </div>
  )
}
