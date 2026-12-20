import { useEffect, useState } from 'react'
import { Clock3, FileText, LockKeyhole, Pause, Play, RotateCcw, TriangleAlert } from 'lucide-react'
import type { Project, RunState } from '../types'
import { labels } from './ProjectLauncher'

export function activeRun(s: RunState) {
  return ['RUNNING', 'INITIALIZING', 'PAUSING'].includes(s.status)
}
export default function TopControlBar({
  project: p,
  run,
  busy,
  execute,
}: {
  project: Project
  run: RunState
  busy: boolean
  execute: (a: string) => void
}) {
  const [seconds, setSeconds] = useState(0)
  const active = activeRun(run),
    pin = p.model_policy.default
  const stopped = run.status === 'PAUSED_ON_ERROR',
    resume = stopped || run.status === 'PAUSED'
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
            <b>模型锁定 · 禁止回退</b>
            {Object.entries(p.model_policy.role_overrides).map(([role, override]) => (
              <p key={role}>
                {role} ·{' '}
                {override
                  ? override.backend +
                    ' / ' +
                    override.model +
                    ' ' +
                    (override.reasoning_effort || '')
                  : '继承默认'}
              </p>
            ))}
            <hr />
            <p>时间预算 {p.execution.max_wall_hours} 小时</p>
          </div>
        </details>
        <span className="ar-status">
          <i className={'dot ' + run.status} />
          {labels[run.status]}
        </span>
        <span className="timer">
          迭代 {run.iteration} / {p.execution.max_iterations}
        </span>
        <span className="timer">
          <Clock3 size={14} /> {time}
        </span>
        <div className="spacer" />
        <button
          className="ar-btn"
          disabled={active || busy || stopped}
          onClick={() => execute('manuscript')}
        >
          <FileText size={15} />
          生成 LaTeX 论文
        </button>
        {active ? (
          <button
            className="ar-btn"
            title="当前原子步骤完成后暂停"
            disabled={busy || run.status === 'PAUSING'}
            onClick={() => execute('pause')}
          >
            <Pause size={15} />
            暂停
          </button>
        ) : (
          <button
            className="ar-btn accent"
            disabled={busy || run.status === 'COMPLETED'}
            onClick={() => execute(resume ? 'resume' : 'run')}
          >
            <Play size={15} />
            {resume ? '继续运行' : run.status === 'COMPLETED' ? '已结束' : '开始研究'}
          </button>
        )}
      </div>
      {stopped && (
        <div className="ar-halt">
          <TriangleAlert size={20} />
          <section>
            <b>已在检查点暂停 · {run.last_error_code}</b>
            <p>
              {run.last_error_backend} / {run.last_error_model} · {run.last_error_message}
            </p>
          </section>
          <button disabled={busy} className="ar-btn" onClick={() => execute('resume')}>
            <RotateCcw size={14} />
            从检查点恢复
          </button>
        </div>
      )}
    </>
  )
}
