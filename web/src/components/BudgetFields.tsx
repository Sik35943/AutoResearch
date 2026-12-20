import { useState } from 'react'
import type { Limits } from '../types'
import { api } from '../api'

export function readLimits(form: FormData, previous?: Limits): Limits {
  const threshold = Number(form.get('reserve') || 0)
  return {
    max_iterations: null,
    max_wall_hours: null,
    branch_timeout_seconds: previous?.branch_timeout_seconds ?? 900,
    codex_reserve_percent: threshold,
    agy_reserve_percent: threshold,
  }
}

export default function BudgetFields({ limits }: { limits?: Limits }) {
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
      {limits && (limits.max_iterations !== null || limits.max_wall_hours !== null) && (
        <small className="effort-note">
          这是旧项目，保存后将移除迭代和累计时长上限，保留原有进度。
        </small>
      )}
    </div>
  )
}
