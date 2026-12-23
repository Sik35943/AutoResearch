import { useCallback, useEffect, useState } from 'react'
import { Pause, Play, RefreshCw, ShieldAlert, XCircle } from 'lucide-react'
import { api } from '../api'
import type {
  V2Challenge,
  V2Claim,
  V2Decision,
  V2EvalAccess,
  V2InboxItem,
  V2Overview,
  V2Scope,
  V2SearchJob,
  V2Support,
} from '../types'
import './v2-control.css'

type SubTab = 'scopes' | 'claims' | 'acceptance' | 'search' | 'eval' | 'decisions'

const pillClass = (status: string) => {
  if (['VALID', 'ACTIVE', 'SATISFIED', 'COMPLETED', 'COMMITTED', 'SETTLED', 'INTERNAL_REVIEWABLE'].includes(status))
    return 'v2-pill ok'
  if (['CONTESTED', 'PENDING_RECHECK', 'WAITING', 'CONDITIONAL', 'PENDING', 'READ', 'PAUSED', 'NEEDS_REVISION', 'UNCERTAIN_HOLD'].includes(status))
    return 'v2-pill warn'
  if (['RETRACTED', 'INVALIDATED', 'OPEN', 'FAILED', 'REJECTED_STALE', 'REJECTED_GUARD', 'REFUTED', 'CANCELLED'].includes(status))
    return 'v2-pill err'
  return 'v2-pill'
}

const fmtMs = (val: number | null) => (val == null ? '—' : `${Math.round(val)} ms`)

export default function V2ControlPlaneView({
  projectId,
  revision,
}: {
  projectId: string
  revision: number
}) {
  const base = `/api/projects/${encodeURIComponent(projectId)}/v2`
  const [sub, setSub] = useState<SubTab>('scopes')
  const [overview, setOverview] = useState<V2Overview>()
  const [scopes, setScopes] = useState<V2Scope[]>([])
  const [inbox, setInbox] = useState<V2InboxItem[]>([])
  const [claims, setClaims] = useState<V2Claim[]>([])
  const [supports, setSupports] = useState<V2Support[]>([])
  const [challenges, setChallenges] = useState<V2Challenge[]>([])
  const [revoked, setRevoked] = useState<{ branch_id: string; sessions: string }[]>([])
  const [searchJobs, setSearchJobs] = useState<V2SearchJob[]>([])
  const [evalAccesses, setEvalAccesses] = useState<V2EvalAccess[]>([])
  const [decisions, setDecisions] = useState<V2Decision[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const [ov, sc, ib, cl, sj, ev, dc] = await Promise.all([
        api<V2Overview>(`${base}/overview`),
        api<{ scopes: V2Scope[] }>(`${base}/scopes`),
        api<{ items: V2InboxItem[] }>(`${base}/inbox?limit=40`),
        api<{
          claims: V2Claim[]
          supports: V2Support[]
          challenges: V2Challenge[]
          revoked_sessions: { branch_id: string; sessions: string }[]
        }>(`${base}/claims`),
        api<{ jobs: V2SearchJob[] }>(`${base}/search-jobs`),
        api<{ accesses: V2EvalAccess[] }>(`${base}/eval-history`),
        api<{ decisions: V2Decision[] }>(`${base}/decisions?limit=40`),
      ])
      setOverview(ov)
      setScopes(sc.scopes)
      setInbox(ib.items)
      setClaims(cl.claims)
      setSupports(cl.supports)
      setChallenges(cl.challenges)
      setRevoked(cl.revoked_sessions)
      setSearchJobs(sj.jobs)
      setEvalAccesses(ev.accesses)
      setDecisions(dc.decisions)
      setError('')
    } catch (err) {
      setError(String(err))
    }
  }, [base])

  useEffect(() => {
    void load()
  }, [load, revision])

  async function act(path: string, body?: unknown) {
    setBusy(true)
    setError('')
    try {
      await api(`${base}${path}`, {
        method: 'POST',
        body: body ? JSON.stringify(body) : undefined,
      })
      await load()
    } catch (err) {
      setError(String(err))
    } finally {
      setBusy(false)
    }
  }

  const axes = overview?.four_axis
  const lat = overview?.latency
  const modeLabel =
    overview?.architecture.mode === 'v2_hierarchical'
      ? 'V2 分层责任 (Plan B)'
      : overview?.architecture.mode === 'v2_planner'
        ? 'V2 单一规划 (Plan A)'
        : 'V1 兼容模式'

  return (
    <section className="v2-panel">
      {error && (
        <div className="ar-error" role="alert">
          {error}
        </div>
      )}
      <div className="v2-axes">
        <div className="v2-axis-card">
          <small>架构模式 · 账务边界</small>
          <strong>{modeLabel}</strong>
          <small>
            {overview?.accounting_boundary.boundary === 'machine_hard_cap'
              ? '全机硬上限（MachineLedger）'
              : '仅限单项目边界'}
          </small>
        </div>
        <div className="v2-axis-card">
          <small>科研达成</small>
          <strong>
            <span className={pillClass(axes?.scientific_status ?? '')}>
              {axes?.scientific_status ?? 'UNEVALUATED'}
            </span>
          </strong>
          <small>未决关键质疑 {axes?.open_challenges ?? 0}</small>
        </div>
        <div className="v2-axis-card">
          <small>运行动作</small>
          <strong>
            <span className={pillClass(axes?.execution_status ?? '')}>
              {axes?.execution_status ?? 'IDLE'}
            </span>
          </strong>
          <small>
            活跃范围 {overview?.counts.active_scopes ?? 0} · 待处理收件{' '}
            {overview?.counts.pending_inbox ?? 0}
          </small>
        </div>
        <div className="v2-axis-card">
          <small>账务结清</small>
          <strong>
            <span className={pillClass(axes?.accounting_status ?? '')}>
              {axes?.accounting_status ?? 'SETTLED'}
            </span>
          </strong>
          <small>不确定预留 {axes?.uncertain_tickets ?? 0}</small>
        </div>
        <div className="v2-axis-card">
          <small>产物可用</small>
          <strong>
            <span className={pillClass(axes?.deliverable_status ?? '')}>
              {axes?.deliverable_status ?? 'DRAFT'}
            </span>
          </strong>
          <small>已撤销会话 {overview?.counts.revoked_sessions ?? 0}</small>
        </div>
      </div>

      {lat && (
        <div className="v2-latency">
          <span>
            <b>T0→T1</b> p50 {fmtMs(lat.t0_to_t1.p50_ms)} / p95 {fmtMs(lat.t0_to_t1.p95_ms)}
          </span>
          <span>
            <b>T1→T2</b> p50 {fmtMs(lat.t1_to_t2.p50_ms)}
          </span>
          <span>
            <b>T2→T3</b> p50 {fmtMs(lat.t2_to_t3.p50_ms)}
          </span>
          <span>
            <b>T3→T4</b> p50 {fmtMs(lat.t3_to_t4.p50_ms)}
          </span>
          <span>
            <b>保护生效(guard)</b> p50 {fmtMs(lat.t1_to_guard.p50_ms)}
          </span>
          <span>
            <b>T0 缺失率</b> {(lat.t0_missing_rate * 100).toFixed(1)}% ({lat.t0_missing_count}/
            {lat.total_inbox_items})
          </span>
          <button type="button" className="ar-btn" onClick={() => void load()} disabled={busy}>
            <RefreshCw size={13} /> 刷新
          </button>
        </div>
      )}

      <div className="v2-subtabs">
        <button type="button" aria-pressed={sub === 'scopes'} onClick={() => setSub('scopes')}>
          责任范围与收件 ({scopes.length} / {inbox.length})
        </button>
        <button type="button" aria-pressed={sub === 'claims'} onClick={() => setSub('claims')}>
          主张与质疑 ({claims.length} / {challenges.length})
        </button>
        <button
          type="button"
          aria-pressed={sub === 'acceptance'}
          onClick={() => setSub('acceptance')}
        >
          验收条目 ({axes?.items.length ?? 0})
        </button>
        <button type="button" aria-pressed={sub === 'search'} onClick={() => setSub('search')}>
          后台检索 ({searchJobs.length})
        </button>
        <button type="button" aria-pressed={sub === 'eval'} onClick={() => setSub('eval')}>
          评估访问史 ({evalAccesses.length})
        </button>
        <button type="button" aria-pressed={sub === 'decisions'} onClick={() => setSub('decisions')}>
          决策记录 ({decisions.length})
        </button>
      </div>

      {sub === 'scopes' && (
        <>
          <div className="v2-grid">
            {scopes.map((sc) => (
              <article className="v2-card" key={sc.scope_id}>
                <header>
                  <code>{sc.scope_id}</code>
                  <span className={pillClass(sc.status)}>{sc.status}</span>
                  <span className="v2-pill">depth {sc.depth}</span>
                  <span className="v2-pill">epoch {sc.owner_epoch}</span>
                  <span className="v2-pill">weight {sc.weight.toFixed(2)}</span>
                </header>
                <div className="v2-muted">
                  未读 {sc.unread_inbox} · 待处置 {sc.pending_inbox} · 任务 {sc.tasks.length} · 等待依赖{' '}
                  {sc.waiting_dependencies.length}
                </div>
                <div className="v2-actions">
                  {sc.status === 'ACTIVE' && sc.depth > 0 && (
                    <button
                      type="button"
                      className="ar-btn"
                      disabled={busy}
                      onClick={() =>
                        void act(`/scopes/${encodeURIComponent(sc.scope_id)}/pause`)
                      }
                    >
                      <Pause size={13} /> 暂停方向
                    </button>
                  )}
                  {sc.status === 'PAUSED' && (
                    <button
                      type="button"
                      className="ar-btn"
                      disabled={busy}
                      onClick={() =>
                        void act(`/scopes/${encodeURIComponent(sc.scope_id)}/resume`)
                      }
                    >
                      <Play size={13} /> 恢复方向
                    </button>
                  )}
                  {sc.status === 'ACTIVE' && (
                    <button
                      type="button"
                      className="ar-btn"
                      disabled={busy}
                      onClick={() =>
                        void act(`/scopes/${encodeURIComponent(sc.scope_id)}/handoff`, {
                          new_owner: `lead-epoch-${sc.owner_epoch + 1}`,
                          reason: 'operator_handoff',
                        })
                      }
                    >
                      移交责任
                    </button>
                  )}
                </div>
                {sc.tasks.length > 0 && (
                  <table className="v2-table">
                    <thead>
                      <tr>
                        <th>任务</th>
                        <th>状态</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sc.tasks.slice(0, 6).map((t) => (
                        <tr key={t.task_id}>
                          <td>
                            <code>{t.task_id}</code> ({t.task_kind})
                          </td>
                          <td>
                            <span className={pillClass(t.status)}>{t.status}</span>
                          </td>
                          <td>
                            {['READY', 'RUNNING', 'WAITING', 'LEASED'].includes(t.status) && (
                              <button
                                type="button"
                                className="ar-btn"
                                disabled={busy}
                                onClick={() =>
                                  void act(`/tasks/${encodeURIComponent(t.task_id)}/cancel`)
                                }
                              >
                                <XCircle size={12} /> 取消
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </article>
            ))}
          </div>
          <h4>收件箱投递轨迹（T1→T4）</h4>
          <table className="v2-table">
            <thead>
              <tr>
                <th>事件</th>
                <th>范围</th>
                <th>类型 / 优先级</th>
                <th>状态</th>
                <th>T0 / guard</th>
              </tr>
            </thead>
            <tbody>
              {inbox.map((item) => (
                <tr key={item.id}>
                  <td>#{item.event_id}</td>
                  <td>
                    <code>{item.scope_id}</code>
                  </td>
                  <td>
                    {item.kind} <span className="v2-pill">{item.priority}</span>
                  </td>
                  <td>
                    <span className={pillClass(item.status)}>{item.status}</span>
                  </td>
                  <td className="v2-muted">
                    T0: {item.t0_ready_at ? item.t0_ready_at.slice(11, 19) : '缺失'} · guard:{' '}
                    {item.guard_applied_at ? item.guard_applied_at.slice(11, 19) : '—'}
                  </td>
                </tr>
              ))}
              {!inbox.length && (
                <tr>
                  <td colSpan={5} className="v2-muted">
                    暂无收件记录。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </>
      )}

      {sub === 'claims' && (
        <>
          {revoked.length > 0 && (
            <div className="v2-card">
              <header>
                <ShieldAlert size={16} />
                <strong>已因前提撤回而重建的会话</strong>
              </header>
              <div className="v2-muted">
                受影响分支：{revoked.map((r) => r.branch_id).join('、')}
              </div>
            </div>
          )}
          <div className="v2-grid">
            {claims.map((c) => {
              const cSupports = supports.filter(
                (s) => s.claim_id === c.claim_id && s.claim_revision === c.revision,
              )
              const cChallenges = challenges.filter(
                (ch) => ch.claim_id === c.claim_id && ch.claim_revision === c.revision,
              )
              return (
                <article className="v2-card" key={`${c.claim_id}@${c.revision}`}>
                  <header>
                    <code>
                      {c.claim_id}@{c.revision}
                    </code>
                    <span className={pillClass(c.validity_status)}>{c.validity_status}</span>
                    <span className="v2-pill">{c.verification_rule_version}</span>
                    <span className="v2-pill">ns:{c.task_namespace}</span>
                  </header>
                  <div>{c.statement}</div>
                  {cSupports.length > 0 && (
                    <div className="v2-muted">
                      支持路径：
                      {cSupports.map((s) => (
                        <span key={s.support_id} className={pillClass(s.status)} style={{ marginRight: 4 }}>
                          {s.support_id} ({s.premise_refs.join(' ∧ ') || 'root'})
                        </span>
                      ))}
                    </div>
                  )}
                  {cChallenges.length > 0 && (
                    <div className="v2-muted">
                      质疑：
                      {cChallenges.map((ch) => (
                        <span key={ch.challenge_id} className={pillClass(ch.status)} style={{ marginRight: 4 }}>
                          {ch.challenge_id} [{ch.severity}] {ch.status}
                        </span>
                      ))}
                    </div>
                  )}
                </article>
              )
            })}
            {!claims.length && <p className="v2-muted">暂无主张修订记录。</p>}
          </div>
        </>
      )}

      {sub === 'acceptance' && (
        <table className="v2-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>原始验收标准（不可变）</th>
              <th>命名空间</th>
              <th>状态</th>
              <th>绑定主张</th>
            </tr>
          </thead>
          <tbody>
            {(axes?.items ?? []).map((item) => (
              <tr key={item.item_id}>
                <td>
                  <code>{item.item_id}</code>
                </td>
                <td>{item.original_text}</td>
                <td>
                  <span className="v2-pill">{item.task_namespace}</span>
                </td>
                <td>
                  <span className={pillClass(item.status)}>{item.status}</span>
                </td>
                <td className="v2-muted">
                  {item.bound_claim_refs.join(', ') || item.reasons.join(', ') || '—'}
                </td>
              </tr>
            ))}
            {!(axes?.items.length ?? 0) && (
              <tr>
                <td colSpan={5} className="v2-muted">
                  未设置结构化验收条目。
                </td>
              </tr>
            )}
          </tbody>
        </table>
      )}

      {sub === 'search' && (
        <table className="v2-table">
          <thead>
            <tr>
              <th>任务</th>
              <th>检索词</th>
              <th>状态</th>
              <th>订阅者</th>
              <th>来源数</th>
            </tr>
          </thead>
          <tbody>
            {searchJobs.map((j) => (
              <tr key={j.job_id}>
                <td>
                  <code>{j.job_id}</code>
                </td>
                <td>{j.query}</td>
                <td>
                  <span className={pillClass(j.status)}>{j.status}</span>
                </td>
                <td className="v2-muted">
                  {j.subscribers.map((s) => `${s.scope_id}(${s.status})`).join(', ')}
                </td>
                <td>{j.sources.length}</td>
              </tr>
            ))}
            {!searchJobs.length && (
              <tr>
                <td colSpan={5} className="v2-muted">
                  暂无后台检索任务。
                </td>
              </tr>
            )}
          </tbody>
        </table>
      )}

      {sub === 'eval' && (
        <table className="v2-table">
          <thead>
            <tr>
              <th>数据集</th>
              <th>指纹</th>
              <th>分支</th>
              <th>类型</th>
              <th>独立性</th>
            </tr>
          </thead>
          <tbody>
            {evalAccesses.map((a) => (
              <tr key={a.id}>
                <td>
                  <code>{a.dataset_id}</code>
                </td>
                <td>
                  <code>{a.source_fingerprint.slice(0, 12)}</code>
                </td>
                <td>{a.branch_id ?? '—'}</td>
                <td>{a.access_kind}</td>
                <td>
                  <span className={a.independence_verified ? 'v2-pill ok' : 'v2-pill err'}>
                    {a.independence_verified ? '独立未污染' : '已被反馈污染'}
                  </span>
                </td>
              </tr>
            ))}
            {!evalAccesses.length && (
              <tr>
                <td colSpan={5} className="v2-muted">
                  暂无评估数据访问记录。
                </td>
              </tr>
            )}
          </tbody>
        </table>
      )}

      {sub === 'decisions' && (
        <table className="v2-table">
          <thead>
            <tr>
              <th>决策</th>
              <th>范围 / epoch</th>
              <th>动作</th>
              <th>状态</th>
              <th>拒绝差异</th>
            </tr>
          </thead>
          <tbody>
            {decisions.map((d) => (
              <tr key={d.decision_id}>
                <td>
                  <code>{d.decision_id}</code>
                </td>
                <td>
                  {d.scope_id} (e{d.owner_epoch})
                </td>
                <td>{d.decision_kind}</td>
                <td>
                  <span className={pillClass(d.status)}>{d.status}</span>
                </td>
                <td className="v2-muted">
                  {d.rejection_diff ? JSON.stringify(d.rejection_diff) : '—'}
                </td>
              </tr>
            ))}
            {!decisions.length && (
              <tr>
                <td colSpan={5} className="v2-muted">
                  暂无方向决策记录。
                </td>
              </tr>
            )}
          </tbody>
        </table>
      )}
    </section>
  )
}
