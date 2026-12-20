import { useEffect, useState } from 'react'
import { Activity, ChevronDown, GitBranch, LoaderCircle, MessagesSquare } from 'lucide-react'
import type { Project, TokenUsage } from '../types'
import { api } from '../api'
import Markdown from './Markdown'
import './activity.css'

const roles: Record<string, string> = {
  literature: '文献调研',
  organizer: '成果整理',
  director: '研究指导',
  explorer: '探索',
  critic: '独立评审',
  harvester: '成果回收',
  synthesizer: '综合',
  manuscript: '论文写作',
}
type Entry = {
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
export type ActivityPage = { items: Entry[]; before: number | null; usage: TokenUsage }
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
export function CurrentWork({
  page,
  open,
  running,
}: {
  page?: ActivityPage
  open: () => void
  running: boolean
}) {
  const items = page?.items.filter((e) => e.kind === 'call' && e.status === 'active')
  if (!items?.length || !running) return null
  return (
    <div className="concurrent-work">
      {items.map((item) => (
        <button type="button" className="current-work" key={item.seq} onClick={open}>
          <LoaderCircle className="animate-spin" size={15} />
          <b>{roles[item.role!] || item.role}</b>
          {item.branch_id && <code>{item.branch_id}</code>}
          <span>{item.model}</span>
          <strong>{item.task}</strong>
          <span>{item.phase}</span>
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
      setOlder((old) => [...(latest?.items ?? []), ...old, ...page.items])
      setCursor(page.before)
    } catch (e) {
      setErr(String(e))
    } finally {
      setBusy(false)
    }
  }
  const entries = Array.from(
    new Map([...older, ...(latest?.items ?? [])].map((row) => [row.seq, row])).values(),
  ).sort((a, b) => b.seq - a.seq)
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
              {active && (
                <p className="act-stage">
                  <LoaderCircle size={14} className="animate-spin" />
                  {item.phase}
                </p>
              )}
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
  project,
  page,
  revision,
  select,
  running,
}: {
  project: Project
  page?: ActivityPage
  revision: number
  select: (id: string) => void
  running: boolean
}) {
  const [filter, setFilter] = useState('')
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
          最新在前 · 只记录实际发生的调用和公开回复。研究指导在阶段复审时查看分支汇总。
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
