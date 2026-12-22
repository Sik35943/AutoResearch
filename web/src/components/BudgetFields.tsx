import { useState } from 'react'
import type { Limits } from '../types'
import { api } from '../api'

export function readLimits(form: FormData, previous?: Limits): Limits {
  const threshold = Number(form.get('reserve') || 0)
  return {
    max_iterations: null,
    max_wall_hours: null,
    branch_timeout_seconds: Number(form.get('timeout') || previous?.branch_timeout_seconds || 900),
    cli_timeout_mode: (form.get('timeoutMode') || 'unlimited') as Limits['cli_timeout_mode'],
    codex_reserve_percent: threshold,
    agy_reserve_percent: threshold,
  }
}

export default function BudgetFields({ limits }: { limits?: Limits }) {
  const [mode, setMode] = useState(limits?.cli_timeout_mode ?? 'unlimited')
  const [timeout, setTimeoutSeconds] = useState(String(limits?.branch_timeout_seconds ?? 900))
  const [values, setValues] = useState<Record<string, number | null>>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(false)
  async function check() {
    setLoading(true)
    setError(false)
    try {
      setValues(await api<Record<string, number | null>>('/api/system/quota'))
    } catch {
      setError(true)
      setValues(undefined)
    } finally {
      setLoading(false)
    }
  }
  return (
    <div className="budget-fields">
      <div className="ar-row">
        <label>
          订阅额度预留（%）
          <input
            name="reserve"
            type="number"
            min="0"
            max="99"
            placeholder="0 为关闭"
            defaultValue={
              limits ? Math.max(limits.codex_reserve_percent, limits.agy_reserve_percent ?? 0) : 10
            }
            required
          />
        </label>
        <button className="ar-btn" type="button" onClick={check} disabled={loading}>
          {loading ? '正在读取…' : '查看剩余额度'}
        </button>
      </div>
      {values && (
        <div className="quota-results" role="status">
          {Object.entries(values).map(([key, n]) => (
            <div key={key}>
              {key}
              <b>{n == null ? '未读取到' : Number(n.toFixed(2)) + '%'}</b>
            </div>
          ))}
        </div>
      )}
      {error && <small role="alert">额度读取失败，请检查本机登录。</small>}
      <small>
        研究时按即将调用的订阅账号和模型组检查。最低剩余额度达到预留线或读取失败时保存并暂停。填 0
        关闭预检，API 密钥模式不参与。
      </small>
      <div className="ar-form-grid">
        <label>
          CLI 超时方式
          <select
            name="timeoutMode"
            value={mode}
            onChange={(e) => setMode(e.target.value as typeof mode)}
          >
            <option value="unlimited">不限时，等待任务完成</option>
            <option value="total">单次调用总时长</option>
            <option value="idle">连续无新活动</option>
          </select>
        </label>
        <label>
          {mode === 'unlimited' ? 'HTTP 请求超时（秒）' : '超时时间（秒）'}
          <input
            required
            type="number"
            min="1"
            step="1"
            name="timeout"
            value={timeout}
            onChange={(e) => setTimeoutSeconds(e.target.value)}
          />
        </label>
      </div>
      <small>
        {mode !== 'unlimited' &&
          Number(timeout) > 0 &&
          '约 ' + Number((Number(timeout) / 60).toFixed(2)) + ' 分钟。'}
        {mode === 'unlimited'
          ? 'Codex 和 Antigravity CLI 将等待任务完成。长时间没有公开更新时只提示，可手动中断。'
          : mode === 'idle'
            ? '收到 CLI 活动事件后重新计时，持续有活动时不限制总时长。长时间静默的工具仍可能超时。'
            : '单次 CLI 调用达到上限就会暂停整个项目，即使工具仍在运行。'}
        HTTP API 始终使用请求超时。
      </small>
      {limits && (limits.max_iterations !== null || limits.max_wall_hours !== null) && (
        <small className="effort-note">
          这是旧项目，保存后将移除迭代和累计时长上限，保留原有进度。
        </small>
      )}
    </div>
  )
}
