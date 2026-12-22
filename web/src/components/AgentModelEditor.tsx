import { useCallback, useState, type Dispatch, type SetStateAction } from 'react'
import { Plus, X } from 'lucide-react'
import type { Branch, ModelPin, Project } from '../types'
import { PinEditor, roles, type useBackendModels } from './ProjectLauncher'

type Policy = Project['model_policy']
type Role = keyof typeof roles
type Catalog = ReturnType<typeof useBackendModels>
export type AgentEdit = {
  role: Role
  branch: string
  choice: ModelPin | 'inherit' | null
}
type SetEdits = Dispatch<SetStateAction<AgentEdit[]>>
export const describe = (pin: ModelPin) =>
  [pin.backend, pin.model, pin.reasoning_effort || '默认强度'].join(' · ')

function override(policy: Policy, { role, branch }: AgentEdit) {
  return branch ? policy.branch_overrides?.[branch]?.[role] : policy.role_overrides[role]
}

export function changedAgents(original: Policy, edits: AgentEdit[]) {
  return edits.filter((edit) => {
    const old = override(original, edit)
    if (edit.choice === 'inherit') return !!old
    return edit.choice && (!old || describe(edit.choice) !== describe(old))
  })
}

export function applyAgents(original: Policy, changes: AgentEdit[]): Policy {
  const role_overrides = { ...original.role_overrides }
  const branch_overrides = { ...original.branch_overrides }
  for (const { role, branch, choice } of changes) {
    if (!choice) continue
    if (!branch) {
      role_overrides[role] = choice === 'inherit' ? null : choice
      continue
    }
    const pins = { ...branch_overrides[branch] }
    if (choice === 'inherit') delete pins[role]
    else pins[role] = choice
    if (Object.keys(pins).length) branch_overrides[branch] = pins
    else delete branch_overrides[branch]
  }
  return { ...original, role_overrides, branch_overrides }
}

function AgentRow({
  edit,
  original,
  codex,
  agy,
  setEdits,
}: {
  edit: AgentEdit
  original: Policy
  codex: Catalog
  agy: Catalog
  setEdits: SetEdits
}) {
  const { role, branch, choice } = edit
  const name = [branch, roles[role]].filter(Boolean).join(' · ')
  const old = override(original, edit)
  const current = old ?? original.role_overrides[role] ?? original.default
  const [effort, setEffort] = useState(current.reasoning_effort)
  const update = useCallback(
    (choice: AgentEdit['choice']) =>
      setEdits((rows) =>
        rows.map((row) => (row.role === role && row.branch === branch ? { ...row, choice } : row)),
      ),
    [role, branch, setEdits],
  )
  return (
    <section className="agent-pin" aria-label={name}>
      <div className="ar-row">
        <h4>{name}</h4>
        <button
          type="button"
          className="ar-icon"
          aria-label={'取消修改' + name}
          onClick={() => setEdits((rows) => rows.filter((row) => row !== edit))}
        >
          <X size={15} />
        </button>
      </div>
      <small>
        当前{old ? '指定' : '继承'} · {describe(current)}
      </small>
      {old && (
        <label className="check-line">
          <input
            type="checkbox"
            checked={choice === 'inherit'}
            onChange={(e) => {
              setEffort(current.reasoning_effort)
              update(e.target.checked ? 'inherit' : current)
            }}
          />
          恢复继承{branch ? '角色设置' : '项目默认模型'}
        </label>
      )}
      {choice !== 'inherit' && (
        <PinEditor
          name={branch + '/' + role + '/'}
          initial={current}
          codexCatalog={codex}
          agyCatalog={agy}
          effort={effort}
          setEffort={setEffort}
          reportPin={update}
        />
      )}
    </section>
  )
}

export default function AgentModelEditor({
  original,
  branches,
  edits,
  setEdits,
  codex,
  agy,
}: {
  original: Policy
  branches: Branch[]
  edits: AgentEdit[]
  setEdits: SetEdits
  codex: Catalog
  agy: Catalog
}) {
  const [branch, setBranch] = useState('')
  const selected = branches.find((node) => node.id === branch)
  const available = branches
    .filter(
      (node) =>
        !['SOLVED', 'VERIFIED', 'PRUNED'].includes(node.status) ||
        node.id === branch ||
        original.branch_overrides?.[node.id],
    )
    .sort((a, b) => Number(b.status === 'ACTIVE') - Number(a.status === 'ACTIVE'))
  const options: Role[] = selected
    ? [selected.epistemic_move === 'SYNTHESIS' ? 'synthesizer' : 'explorer', 'critic', 'harvester']
    : (Object.keys(roles) as Role[])
  return (
    <>
      <div className="agent-picker">
        <label>
          添加 Agent
          <select value={branch} onChange={(e) => setBranch(e.target.value)}>
            <option value="">项目角色 · 适用于所有未单独配置的分支</option>
            {available.map((node) => (
              <option key={node.id} value={node.id}>
                {node.status === 'ACTIVE' && '运行中 · '}
                {original.branch_overrides?.[node.id] && '已指定 · '}
                {node.id} · {node.title}
              </option>
            ))}
          </select>
        </label>
        <div className="ar-row">
          {options.map((role) => {
            const pin =
              original.branch_overrides?.[branch]?.[role] ??
              original.role_overrides[role] ??
              original.default
            return (
              <button
                key={role}
                type="button"
                className="ar-btn"
                title={describe(pin)}
                disabled={edits.some((row) => row.role === role && row.branch === branch)}
                onClick={() => setEdits((rows) => [{ role, branch, choice: pin }, ...rows])}
              >
                <Plus size={13} /> {roles[role]}
              </button>
            )
          })}
        </div>
        <small>
          可连续添加多个角色或分支，一次保存。添加后会单独锁定所选模型，分支设置优先于角色设置。
        </small>
      </div>
      {edits.map((edit) => (
        <AgentRow
          key={edit.branch + '/' + edit.role}
          edit={edit}
          original={original}
          codex={codex}
          agy={agy}
          setEdits={setEdits}
        />
      ))}
    </>
  )
}
