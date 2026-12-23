import { useEffect, useState } from 'react'
import {
  ArrowLeftRight,
  Clock3,
  FileText,
  LockKeyhole,
  Pause,
  Play,
  RotateCcw,
  TriangleAlert,
} from 'lucide-react'
import type { Branch, Project, RunState } from '../types'
import { labels, roles } from './ProjectLauncher'
import ModelSwitcher from './ModelSwitcher'
import BudgetFields, { readLimits } from './BudgetFields'
import { api } from '../api'

const reasons: Record<string, string> = {
  requested: '已按请求保存并暂停',
  interrupted: '已手动中断，恢复时将重试未完成的调用',
  iterations: '已达到迭代上限',
  time: '已达到累计时长上限',
  budget: '已达到原运行预算',
  quota_reserve: '剩余额度已到预留线',
  quota_unknown: '无法读取订阅额度，请检查登录或调整预留设置',
  no_pending_branches: '当前没有待执行分支',
}
const actions: Record<string, string> = {
  literature: '文献调研',
  organizer: '成果整理（复用已保存的研究报告）',
  manuscript: '论文写作',
  critic: '独立评审',
  explorer: '探索',
  harvester: '成果回收',
  director: '研究指导',
  scope_lead: '方向负责人决策',
  synthesizer: '综合',
  python_sandbox: 'Python 验证',
  local_references: '文献检索',
}

export function activeRun(s: RunState) {
  return ['RUNNING', 'INITIALIZING', 'PAUSING'].includes(s.status)
}
export default function TopControlBar({
  project: p,
  branches,
  run,
  busy,
  execute,
  refresh,
}: {
  project: Project
  branches: Branch[]
  run: RunState
  busy: boolean
  execute: (a: string) => void
  refresh: () => void
}) {
  const [seconds, setSeconds] = useState(0)
  const [editing, setEditing] = useState(false)
  const [switching, setSwitching] = useState(false)
  const [changed, setChanged] = useState('')
  const [interrupting, setInterrupting] = useState(false)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const limits = run.limits ?? p.execution
  const spent =
    (limits.max_iterations !== null && run.iteration >= limits.max_iterations) ||
    (limits.max_wall_hours !== null && (run.elapsed_seconds ?? 0) >= limits.max_wall_hours * 3600)
  const next = run.next_action
  const step =
    run.branch_actions?.length && next?.role !== 'manuscript'
      ? run.branch_actions.map((a) => a.branch_id + ' · ' + (actions[a.role] ?? a.role)).join('，')
      : next
        ? [next.branch_id, actions[next.role] ?? next.role].filter(Boolean).join(' · ')
        : ''
  const edit = () => {
    setEditing(true)
    setError('')
  }
  async function change(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setSaving(true)
    try {
      await api('/api/projects/' + p.project_id + '/budget', {
        method: 'PUT',
        body: JSON.stringify(readLimits(new FormData(e.currentTarget), limits)),
      })
      setEditing(false)
    } catch (e) {
      setError(String(e))
    } finally {
      setSaving(false)
    }
  }
  const active = activeRun(run),
    pin = p.model_policy.default
  const stopped = run.status === 'PAUSED_ON_ERROR',
    resume = stopped || run.status === 'PAUSED'
  const legacySynthesisError =
    run.last_error_code === 'schema_violation' &&
    run.last_error_message === 'Synthesis requires distinct parents'
  useEffect(() => {
    if (run.status !== 'PAUSING') setInterrupting(false)
  }, [run.status])
  useEffect(() => {
    setSeconds(Math.floor(run.elapsed_seconds || 0))
    if (!active) return
    const timer = setInterval(() => setSeconds((s) => s + 1), 1000)
    return () => clearInterval(timer)
  }, [run, active])
  const time = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((x) => String(x).padStart(2, '0'))
    .join(':')
  return (
    <>
      <div className="controls">
        <details className="pin-info">
          <summary>
            <LockKeyhole size={14} />
            {pin.backend} / {pin.model} {pin.reasoning_effort && '· ' + pin.reasoning_effort}
          </summary>
          <div>
            <b>项目模型 · 仅手动切换</b>
            {Object.entries(p.model_policy.role_overrides).map(([role, override]) => (
              <p key={role}>
                {roles[role as keyof typeof roles] ?? role} ·{' '}
                {override
                  ? override.backend +
                    ' / ' +
                    override.model +
                    ' ' +
                    (override.reasoning_effort || '')
                  : '继承默认'}
              </p>
            ))}
            {Object.entries(p.model_policy.branch_overrides ?? {}).map(([id, pins]) =>
              Object.entries(pins).map(([role, override]) => (
                <p key={id + '/' + role}>
                  {id} · {roles[role as keyof typeof roles]} · {override.backend} / {override.model}{' '}
                  {override.reasoning_effort}
                </p>
              )),
            )}
            <hr />
            <p>
              Codex 预留 {limits.codex_reserve_percent}% · Antigravity 预留{' '}
              {limits.agy_reserve_percent ?? 0}%
            </p>
          </div>
        </details>
        <button type="button" className="ar-btn" disabled={busy} onClick={() => setSwitching(true)}>
          <ArrowLeftRight size={14} /> 切换模型
        </button>
        <span className="ar-status">
          <i className={'dot ' + run.status} />
          {labels[run.status]}
        </span>
        {p.execution.architecture?.mode && (
          <span className="v2-badge" title="当前课题编排架构模式">
            {p.execution.architecture.mode === 'v2_hierarchical'
              ? 'V2·分层'
              : p.execution.architecture.mode === 'v2_planner'
                ? 'V2·规划'
                : 'V1·兼容'}
          </span>
        )}
        <span className="timer" title="成功提交一次分支步骤计为一次迭代">
          已提交 {run.iteration} 步
        </span>
        <span className="timer">
          <Clock3 size={14} /> {time}
        </span>
        <div className="spacer" />
        {!active && !spent && run.status !== 'COMPLETED' && (
          <button className="ar-btn" disabled={busy} onClick={edit}>
            额度与超时
          </button>
        )}
        <button
          className="ar-btn"
          disabled={active || busy || stopped || next?.role === 'manuscript'}
          onClick={() => execute('manuscript')}
        >
          <FileText size={15} />
          生成 LaTeX 论文
        </button>
        {active ? (
          <button
            className="ar-btn"
            title="等待当前调用返回，保存进度，不再派发新任务"
            disabled={busy || run.status === 'PAUSING'}
            onClick={() => execute('pause')}
          >
            <Pause size={15} />
            {run.status === 'PAUSING' ? '等待落盘' : '收尾并暂停'}
          </button>
        ) : (
          <button
            className="ar-btn accent"
            disabled={busy || run.status === 'COMPLETED'}
            onClick={() => (spent ? edit() : execute(resume ? 'resume' : 'run'))}
          >
            <Play size={15} />
            {run.status === 'COMPLETED'
              ? '已结束'
              : spent
                ? '移除旧上限'
                : resume
                  ? '从检查点继续'
                  : '开始研究'}
          </button>
        )}
      </div>
      {switching && (
        <ModelSwitcher
          project={p}
          branches={branches}
          run={run}
          onClose={() => setSwitching(false)}
          onSaved={(message) => {
            setSwitching(false)
            setChanged(message)
            refresh()
          }}
        />
      )}
      {changed && (
        <div className="ar-drain" role="status">
          {changed}{' '}
          <button type="button" onClick={() => setChanged('')}>
            知道了
          </button>
        </div>
      )}
      {run.status === 'PAUSING' && (
        <div className="ar-drain">
          已停止派发新任务，正在等待当前调用返回并保存。显示“已暂停”后再关闭服务。
          <button className="ar-btn" disabled={busy} onClick={() => setInterrupting(true)}>
            立即中断
          </button>
        </div>
      )}
      {interrupting && run.status === 'PAUSING' && (
        <div className="ar-overlay">
          <div className="ar-form" role="alertdialog" aria-label="中断当前研究">
            <header>
              <h2>中断所有在途调用？</h2>
            </header>
            <div className="form-body">
              已保存的检查点会保留。尚未返回的内容可能丢失，恢复后可能需要重新调用并消耗额度。
            </div>
            <footer>
              <button className="ar-btn" onClick={() => setInterrupting(false)}>
                继续等待
              </button>
              <button
                className="ar-btn accent"
                disabled={busy}
                onClick={() => {
                  setInterrupting(false)
                  execute('interrupt')
                }}
              >
                确认中断
              </button>
            </footer>
          </div>
        </div>
      )}
      {run.status === 'PAUSED' && (
        <div className="ar-drain">
          {run.pause_reason?.startsWith('quota_') &&
            (run.quota_backend === 'agy_cli' ? 'Antigravity · ' : 'Codex · ')}
          {reasons[run.pause_reason ?? ''] ?? '已保留检查点'}
          {run.pause_reason === 'quota_reserve' &&
            run.quota_remaining != null &&
            '（剩余 ' + run.quota_remaining + '%）'}
          {' · 已提交 ' + run.iteration + ' 步'}
          {step && ' · 待继续 ' + step}
          {spent ? ' · 请移除旧上限后继续。' : ''}
        </div>
      )}
      {editing && (
        <div className="ar-overlay">
          <form className="ar-form" onSubmit={change} role="dialog" aria-label="额度与超时">
            <header>
              <h2>额度与超时</h2>
            </header>
            <div className="form-body">
              <p>
                已提交 {run.iteration} 步 · {time}。保存后保留检查点和模型锁定。
              </p>
              <BudgetFields limits={limits} />
              {error && (
                <span role="alert" className="ar-error">
                  {error}
                </span>
              )}
            </div>
            <footer>
              <button className="ar-btn" type="button" onClick={() => setEditing(false)}>
                取消
              </button>
              <button className="ar-btn accent" disabled={saving}>
                保存设置
              </button>
            </footer>
          </form>
        </div>
      )}
      {stopped && (
        <div className="ar-halt">
          <TriangleAlert size={20} />
          <section>
            <b>
              已在检查点暂停 ·{' '}
              {legacySynthesisError
                ? '上次综合分支的来源不足'
                : run.last_error_code === 'timeout'
                  ? '调用超时'
                  : run.last_error_code}
            </b>
            {legacySynthesisError && (
              <p>
                恢复后会重新核对分支来源。仅有一个父分支的子任务会保留为深入推导。
                已保存的研究报告可复用。
              </p>
            )}
            {run.last_error_code === 'timeout' && (
              <p>
                {limits.cli_timeout_mode === 'unlimited' && run.last_error_backend !== 'http_api'
                  ? '上次调用超时。当前 CLI 已设为不限时，可直接恢复。'
                  : '上次调用超时，可调整超时后再恢复。'}
                未返回的调用可能需要重做。
              </p>
            )}
            {step && <p>待继续 {step}</p>}
            <p>
              {run.last_error_backend} / {run.last_error_model} · {run.last_error_message}
            </p>
          </section>
          {run.last_error_code === 'timeout' && (
            <button type="button" className="ar-btn" disabled={busy} onClick={edit}>
              调整超时
            </button>
          )}
          <button
            disabled={busy}
            className="ar-btn"
            onClick={() => (spent ? edit() : execute('resume'))}
          >
            <RotateCcw size={14} />
            从检查点恢复
          </button>
        </div>
      )}
    </>
  )
}
