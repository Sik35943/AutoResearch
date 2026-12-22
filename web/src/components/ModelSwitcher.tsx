import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ArrowLeftRight, X } from 'lucide-react'
import { api } from '../api'
import type { ModelPin, Project, RunState } from '../types'
import { PinEditor, roles, useBackendModels } from './ProjectLauncher'

const targets = { default: '项目默认模型', all: '全部角色', ...roles }
type Target = keyof typeof targets
const describe = (pin: ModelPin) =>
  [pin.backend, pin.model, pin.reasoning_effort || '默认强度'].join(' · ')

export default function ModelSwitcher({
  project,
  run,
  onClose,
  onSaved,
}: {
  project: Project
  run: RunState
  onClose: () => void
  onSaved: (message: string) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [original] = useState(project.model_policy)
  const [target, setTarget] = useState<Target>('default')
  const current = original.role_overrides[target] ?? original.default
  const [effort, setEffort] = useState(current.reasoning_effort)
  const [choice, setChoice] = useState<ModelPin | null>(current)
  const [inherit, setInherit] = useState(false)
  const [restart, setRestart] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const codex = useBackendModels('/api/system/codex/models', 'Codex 未返回可见模型。', true)
  const agy = useBackendModels('/api/system/agy/models', 'Antigravity 未返回可见模型。', true)
  const active = ['INITIALIZING', 'RUNNING', 'PAUSING'].includes(run.status)
  const isRole = target !== 'default' && target !== 'all'
  const pin = inherit ? original.default : choice
  const overridden = Object.values(original.role_overrides).some(Boolean)
  const unchanged = inherit
    ? !original.role_overrides[target]
    : pin && describe(pin) === describe(current) && !(target === 'all' && overridden)
  const interrupt = active && restart
  const needsCriteria =
    pin?.reasoning_effort === 'persistent' &&
    !project.problem.success_criteria.some((text) => text.trim())

  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!pin || busy || unchanged || needsCriteria) return
    const policy = {
      ...original,
      default: isRole ? original.default : pin,
      role_overrides: isRole
        ? { ...original.role_overrides, [target]: inherit ? null : pin }
        : target === 'all'
          ? {}
          : original.role_overrides,
    }
    setBusy(true)
    setError('')
    try {
      await api('/api/projects/' + project.project_id + '/model-policy', {
        method: 'PUT',
        body: JSON.stringify({ expected: original, policy, restart: interrupt }),
      })
      onSaved(
        targets[target] +
          '已切换为 ' +
          describe(pin) +
          (interrupt ? '，已请求从检查点续跑。' : '。'),
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }
  return (
    <dialog
      ref={dialog}
      className="switch-dialog"
      aria-labelledby="switch-title"
      onCancel={(e) => {
        e.preventDefault()
        if (!busy) onClose()
      }}
    >
      <form className="ar-form" onSubmit={save}>
        <header>
          <h2 id="switch-title">
            <ArrowLeftRight size={17} /> 切换模型
          </h2>
          <button
            type="button"
            className="ar-icon"
            disabled={busy}
            onClick={onClose}
            aria-label="关闭"
          >
            <X size={18} />
          </button>
        </header>
        <div className="form-body">
          <fieldset className="model-preferences" disabled={busy}>
            <label>
              切换范围
              <select
                value={target}
                onChange={(e) => {
                  const key = e.target.value as Target
                  const initial = original.role_overrides[key] ?? original.default
                  setTarget(key)
                  setChoice(initial)
                  setEffort(initial.reasoning_effort)
                  setInherit(false)
                  setRestart(false)
                  setError('')
                }}
              >
                {Object.entries(targets).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <small>
              当前{isRole && !original.role_overrides[target] ? '继承项目默认' : ''} ·{' '}
              {describe(current)}
              {target === 'default' && '。已有单独配置的角色不变。'}
              {target === 'all' && '。全部角色将统一使用新模型，并清除角色单独配置。'}
            </small>
            {isRole && original.role_overrides[target] && (
              <label className="check-line">
                <input
                  type="checkbox"
                  checked={inherit}
                  onChange={(e) => {
                    setInherit(e.target.checked)
                    setChoice(current)
                    setEffort(current.reasoning_effort)
                  }}
                />
                恢复继承项目默认模型 · {original.default.model}
              </label>
            )}
            {!inherit && (
              <PinEditor
                key={target}
                name="switch"
                initial={current}
                codexCatalog={codex}
                agyCatalog={agy}
                effort={effort}
                setEffort={setEffort}
                reportPin={setChoice}
              />
            )}
            {needsCriteria && (
              <small className="effort-alert" role="alert">
                此项目没有验收标准，请选择其他推理强度。
              </small>
            )}
            <small>
              只修改这个项目。后续任务会把所需的研究材料发送到所选后端，并使用其额度。
              已保存的报告和黑板成果会保留，切换模型后会话可能重建。
            </small>
            {active && (
              <>
                <label className="check-line">
                  <input
                    type="checkbox"
                    checked={restart}
                    onChange={(e) => setRestart(e.target.checked)}
                  />
                  中断本项目所有在途调用，切换后立即从检查点续跑
                </label>
                <small className={interrupt ? 'effort-alert' : 'effort-note'}>
                  {interrupt
                    ? '未返回的内容可能丢失。即使只切换一个角色，其他在途任务也会中断，重试可能重复消耗额度。'
                    : run.status === 'PAUSING'
                      ? '继续等待当前调用收尾。暂停后，手动恢复时使用新配置。'
                      : '进行中的调用及其工具往返会继续，后续任务使用新配置。'}
                </small>
              </>
            )}
          </fieldset>
          {error && (
            <div role="alert" className="ar-error">
              {error}
            </div>
          )}
        </div>
        <footer>
          <button type="button" className="ar-btn" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button className="ar-btn accent" disabled={busy || !pin || !!unchanged || needsCriteria}>
            {busy ? '切换中…' : interrupt ? '确认中断并切换' : '确认切换'}
          </button>
        </footer>
      </form>
    </dialog>
  )
}
