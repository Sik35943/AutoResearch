import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import {
  ArchiveRestore,
  ArrowRight,
  ChevronRight,
  FolderOpen,
  FolderPlus,
  FolderKanban,
  Layers3,
  LockKeyhole,
  RefreshCw,
  Plus,
  X,
  Network,
  Settings2,
  Sparkles,
} from 'lucide-react'
import TopicAdvisor, { CopyDraft, type Draft } from './TopicAdvisor'
import { api } from '../api'
import BudgetFields, { readLimits } from './BudgetFields'
import VoiceInput from './VoiceInput'
import { tokens } from './ResearchActivity'
import {
  codexEfforts,
  standardEfforts,
  type Doctor,
  type ModelPin,
  type Project,
  type ReasoningEffort,
} from '../types'

export const labels: Record<string, string> = {
  IDLE: '未开始',
  RUNNING: '运行中',
  INITIALIZING: '初始化中',
  PAUSING: '正在收尾',
  PAUSED: '已暂停',
  COMPLETED: '已结束',
  PAUSED_ON_ERROR: '异常暂停',
}
type Mode = 'new' | 'open' | 'import' | null
type Props = {
  projects: Project[]
  active: string
  choose: (p?: Project) => void
  settings: () => void
  doctor: Doctor | null
}
export const roles = {
  director: '研究指导',
  scope_lead: '方向负责人',
  explorer: '探索',
  critic: '独立评审',
  harvester: '成果回收',
  synthesizer: '综合',
  manuscript: '论文写作',
  literature: '文献调研',
}

type CatalogEntry = {
  model: string
  display_name: string
  is_default: boolean
  efforts: ReasoningEffort[]
}

export function useBackendModels(endpoint: string, emptyMessage: string, enabled: boolean) {
  const [items, setItems] = useState<CatalogEntry[]>([])
  const [loading, setLoading] = useState(enabled)
  const [error, setError] = useState('')
  const [attempt, retry] = useState(0)
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    setLoading(true)
    setError('')
    api<CatalogEntry[]>(endpoint, { signal: controller.signal })
      .then((models) => {
        if (controller.signal.aborted) return
        setItems(models)
        if (!models.length) setError(emptyMessage)
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(e.message || '读取模型列表失败。')
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [endpoint, emptyMessage, enabled, attempt])
  return { items, loading, error, refresh: () => retry((n) => n + 1) }
}

export function PinEditor({
  name,
  reportPin,
  initial,
  codexCatalog,
  agyCatalog,
  effort,
  setEffort,
}: {
  name: string
  reportPin?: (pin: ModelPin | null) => void
  initial?: ModelPin | null
  codexCatalog: ReturnType<typeof useBackendModels>
  agyCatalog: ReturnType<typeof useBackendModels>
  effort: ReasoningEffort | null
  setEffort: (value: ReasoningEffort | null) => void
}) {
  const [backend, setBackend] = useState<string>(initial?.backend ?? 'codex_cli')
  const [manual, setManual] = useState(false)
  const [model, setModel] = useState(initial?.model ?? '')
  const isCodex = backend === 'codex_cli'
  const isAgy = backend === 'agy_cli'
  const hasCatalog = isCodex || isAgy
  const catalog = isAgy ? agyCatalog : codexCatalog
  const catalogLabel = isAgy ? 'Antigravity' : 'Codex'
  const match = hasCatalog ? catalog.items.find((item) => item.model === model.trim()) : undefined
  const missingSaved =
    !catalog.loading && !match && !!model && initial?.model === model && initial.backend === backend
  const custom =
    !hasCatalog || manual || missingSaved || (!catalog.loading && !catalog.items.length)
  const efforts: readonly ReasoningEffort[] =
    match?.efforts ?? (isCodex ? codexEfforts : standardEfforts)
  const unavailable = !catalog.loading && !custom && !!model && !match
  const invalidEffort = effort !== null && !efforts.includes(effort)
  useEffect(() => {
    reportPin?.(
      model.trim() && !invalidEffort && !unavailable
        ? { backend: backend as ModelPin['backend'], model: model.trim(), reasoning_effort: effort }
        : null,
    )
  }, [reportPin, model, backend, effort, invalidEffort, unavailable])
  return (
    <div className="pin-editor">
      <div className="pin-fields">
        <select
          name={name + 'backend'}
          aria-label="后端"
          value={backend}
          onChange={(e) => {
            setBackend(e.target.value)
            setModel('')
            setManual(false)
            setEffort('medium')
          }}
        >
          <option value="codex_cli">Codex CLI</option>
          <option value="agy_cli">AGY CLI</option>
          <option value="http_api">HTTP API</option>
        </select>
        {custom ? (
          <input
            className="pin-model"
            name={name + 'model'}
            required
            placeholder="精确模型 ID"
            aria-label="精确模型 ID"
            value={model}
            autoComplete="off"
            onChange={(e) => {
              setManual(true)
              setModel(e.target.value)
            }}
          />
        ) : (
          <select
            className="pin-model"
            name={name + 'model'}
            aria-label={catalogLabel + ' 模型'}
            required
            value={unavailable ? '' : model}
            onChange={(e) => {
              const nextModel = e.target.value
              setModel(nextModel)
              const picked = catalog.items.find((item) => item.model === nextModel)
              if (picked) {
                if (!picked.efforts.length) {
                  setEffort(null)
                } else if (effort !== null && !picked.efforts.includes(effort)) {
                  setEffort(picked.efforts[picked.efforts.length - 1])
                }
              }
            }}
          >
            <option value="" disabled>
              {unavailable
                ? '请重新选择模型'
                : catalog.loading
                  ? '正在读取模型…'
                  : '选择 ' + catalogLabel + ' 模型'}
            </option>
            {catalog.loading && model && !match && <option value={model}>{model}</option>}
            {catalog.items.map((item) => (
              <option key={item.model} value={item.model} title={item.display_name}>
                {item.display_name !== item.model
                  ? `${item.display_name} (${item.model})`
                  : item.model}
                {item.is_default ? ' · 默认' : ''}
              </option>
            ))}
          </select>
        )}
        <select
          aria-label="推理强度"
          required
          value={invalidEffort ? '' : (effort ?? 'default')}
          name={name + 'effort'}
          onChange={(e) =>
            setEffort(e.target.value === 'default' ? null : (e.target.value as ReasoningEffort))
          }
        >
          {invalidEffort && (
            <option value="" disabled>
              请重选强度
            </option>
          )}
          <option value="default">默认强度</option>
          {efforts.map((item) => (
            <option key={item}>{item}</option>
          ))}
        </select>
      </div>
      {invalidEffort ? (
        <small role="alert" className="effort-alert">
          所选模型不支持 {effort}，请重新选择推理强度。
        </small>
      ) : effort === 'persistent' ? (
        <small className="effort-note">持续推理适用于长任务，需要可验证的验收标准。</small>
      ) : null}
      {hasCatalog && (
        <div className="pin-source">
          <span>
            {catalog.loading
              ? '正在查询本机 ' + catalogLabel + ' CLI…'
              : catalog.error ||
                (missingSaved
                  ? '已保留原 ID，当前列表未列出此模型。'
                  : unavailable
                    ? '此前的模型已不在列表中。'
                    : '本机 ' + catalogLabel + ' · ' + catalog.items.length + ' 个模型')}
          </span>
          <button
            type="button"
            onClick={catalog.refresh}
            disabled={catalog.loading}
            aria-label="刷新模型列表"
          >
            <RefreshCw size={12} className={catalog.loading ? 'animate-spin' : ''} />
            刷新
          </button>
          {(!custom || catalog.items.length > 0) && (
            <button
              type="button"
              onClick={() => {
                if (missingSaved) setModel('')
                setManual(!custom)
              }}
            >
              {custom ? '返回列表' : '手动输入'}
            </button>
          )}
        </div>
      )}
    </div>
  )
}

type Policy = Project['model_policy']
const defaultsPath = '/api/system/model-defaults'

function savePolicy(policy: Policy) {
  return api<Policy>(defaultsPath, { method: 'PUT', body: JSON.stringify(policy) })
}

function ProjectForm({
  mode,
  close,
  choose,
}: {
  mode: Exclude<Mode, null>
  close: () => void
  choose: Props['choose']
}) {
  const [overrides, setOverrides] = useState<string[]>([])
  const [advisor, setAdvisor] = useState(false)
  const [thinking, setThinking] = useState(false)
  const [listening, setListening] = useState(false)
  const voice = { active: listening, setActive: setListening }
  const dictation = (name: string, label: string, key: keyof Draft) => (
    <VoiceInput
      {...voice}
      name={name}
      label={label}
      disabled={thinking || busy}
      onText={(value) => setDraft((prev) => ({ ...prev, [key]: value }))}
    />
  )
  const [draft, setDraft] = useState<Draft>({ title: '', statement: '', criteria: '' })
  const [director, setDirector] = useState<ModelPin | null>(null)
  const modelArea = useRef<HTMLFieldSetElement>(null)
  const bodyRef = useRef<HTMLDivElement>(null)
  function configure() {
    const name = overrides.includes('director') ? 'director' : ''
    if (name) modelArea.current?.querySelector('details')?.setAttribute('open', '')
    const field = modelArea.current?.querySelector<HTMLElement>('[name="' + name + 'model"]')
    field?.scrollIntoView({ block: 'center' })
    field?.focus()
  }
  function applyDraft(next: Draft) {
    setDraft(next)
    bodyRef.current?.scrollIntoView({ block: 'start' })
    bodyRef.current?.scrollTo({ top: 0 })
  }
  const [defaults, setDefaults] = useState<Policy | null | undefined>(
    mode === 'new' ? undefined : null,
  )
  const [remember, setRemember] = useState(true)
  const [notice, setNotice] = useState('')
  const codexCatalog = useBackendModels(
    '/api/system/codex/models',
    'Codex 未返回可见模型。',
    mode === 'new',
  )
  const agyCatalog = useBackendModels(
    '/api/system/agy/models',
    'Antigravity 未返回可见模型。',
    mode === 'new',
  )
  const [efforts, setEfforts] = useState<Record<string, ReasoningEffort | null>>({})
  const effortFor = (key: string) => (Object.hasOwn(efforts, key) ? efforts[key] : 'medium')
  const persistent = ['', ...overrides].some((key) => effortFor(key) === 'persistent')
  const editor = (name: string) => (
    <PinEditor
      name={name}
      reportPin={
        name === (overrides.includes('director') ? 'director' : '') ? setDirector : undefined
      }
      initial={name ? defaults?.role_overrides[name] : defaults?.default}
      codexCatalog={codexCatalog}
      agyCatalog={agyCatalog}
      effort={effortFor(name)}
      setEffort={(value) => setEfforts((current) => ({ ...current, [name]: value }))}
    />
  )
  const [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const file = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (mode !== 'new') return
    const controller = new AbortController()
    api<Policy | null>(defaultsPath, { signal: controller.signal })
      .then((policy) => {
        if (controller.signal.aborted) return
        if (policy) {
          const saved: Record<string, ReasoningEffort | null> = {
            '': policy.default.reasoning_effort,
          }
          const enabled = Object.keys(roles).filter((key) => policy.role_overrides[key])
          for (const key of enabled) saved[key] = policy.role_overrides[key]!.reasoning_effort
          setEfforts(saved)
          setOverrides(enabled)
        }
        setDefaults(policy)
      })
      .catch(() => {
        if (controller.signal.aborted) return
        setRemember(false)
        setError('无法读取本机模型偏好，仍可手动配置本次课题。')
        setDefaults(null)
      })
    return () => controller.abort()
  }, [mode])
  function policyFrom(form: FormData): Policy {
    const value = (k: string) => String(form.get(k) ?? '').trim()
    const pin = (n: string): ModelPin => ({
      backend: value(n + 'backend') as ModelPin['backend'],
      model: value(n + 'model'),
      reasoning_effort: effortFor(n),
    })
    return {
      strict_pin: true,
      halt_on_error: true,
      default: pin(''),
      role_overrides: Object.fromEntries(overrides.map((r) => [r, pin(r)])),
    }
  }
  async function saveNow(form: HTMLFormElement) {
    for (const input of form.querySelectorAll<HTMLInputElement | HTMLSelectElement>(
      '.pin-fields input, .pin-fields select',
    )) {
      if (!input.checkValidity()) {
        const section = input.closest('details')
        if (section) section.open = true
        input.reportValidity()
        return
      }
    }
    setBusy(true)
    setError('')
    try {
      const saved = await savePolicy(policyFrom(new FormData(form)))
      setDefaults(saved)
      setNotice('已保存，下次新建课题时自动填入。')
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (busy || thinking || listening || defaults === undefined) return
    setBusy(true)
    setError('')
    const form = new FormData(e.currentTarget)
    const value = (k: string) => String(form.get(k) ?? '').trim()
    const data =
      mode === 'new'
        ? {
            name: value('name'),
            problem: {
              title: value('name'),
              statement: value('statement'),
              success_criteria: value('criteria')
                .split('\n')
                .map((item) => item.trim())
                .filter(Boolean),
            },
            model_policy: policyFrom(form),
            execution: {
              ...readLimits(form),
              enabled_tools: { exa_search: form.has('exa') },
              architecture: {
                mode: value('architecture_mode') || 'v2_hierarchical',
                cross_direction_matching: form.has('cross_direction_matching'),
                machine_hard_cap: form.has('machine_hard_cap'),
              },
            },
          }
        : { path: value('path') }
    try {
      const project = await api<Project>('/api/projects' + (mode === 'new' ? '' : '/' + mode), {
        method: 'POST',
        body: mode === 'import' ? form : JSON.stringify(data),
      })
      if (mode === 'new' && remember) {
        try {
          await savePolicy(project.model_policy)
        } catch {
          window.alert('课题已创建，但未能保存本机模型偏好。')
        }
      }
      close()
      choose(project)
    } catch (e) {
      setError(String(e))
      setBusy(false)
    }
  }
  return (
    <div
      className="ar-overlay"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy && !thinking && !advisor && !listening) close()
      }}
    >
      <form
        className={'ar-form' + (advisor ? ' advisor-open' : '')}
        role="dialog"
        aria-modal="true"
        onSubmit={submit}
        onKeyDown={(e) => {
          if (
            mode === 'new' &&
            e.key === 'Enter' &&
            e.target instanceof HTMLInputElement &&
            !e.nativeEvent.isComposing
          )
            e.preventDefault()
        }}
      >
        <header>
          <h2>{{ new: '新建研究课题', open: '打开本机项目', import: '导入便携项目包' }[mode]}</h2>
          {mode === 'new' && (
            <button
              type="button"
              className="ar-btn advisor-toggle"
              aria-expanded={advisor}
              disabled={listening}
              onClick={() => setAdvisor(!advisor)}
            >
              <Sparkles size={15} />
              {advisor ? '收起助手' : '提示词助手'}
            </button>
          )}
          <button
            type="button"
            aria-label="关闭"
            className="ar-icon"
            disabled={busy || thinking}
            onClick={close}
          >
            <X size={18} />
          </button>
        </header>
        <div className="topic-layout">
          {mode === 'new' && (
            <TopicAdvisor
              voice={voice}
              open={advisor}
              draft={draft}
              setDraft={applyDraft}
              director={director}
              busy={thinking}
              setBusy={setThinking}
              configure={configure}
            />
          )}
          <div className="form-body" ref={bodyRef}>
            {mode === 'new' ? (
              <>
                {advisor && (
                  <div className="advisor-draft-head">
                    <b>课题草稿</b>
                    <small>可以直接编辑，确认后再创建</small>
                  </div>
                )}
                <div className="voice-field">
                  <div>
                    <label htmlFor="topic-name">课题名称</label>
                    {dictation('name', '课题名称', 'title')}
                  </div>
                  <input
                    id="topic-name"
                    name="name"
                    value={draft.title}
                    readOnly={thinking || listening}
                    onChange={(e) => setDraft({ ...draft, title: e.target.value })}
                    required
                    autoFocus
                    placeholder="为研究课题命名"
                    maxLength={100}
                  />
                </div>
                <div className="voice-field">
                  <div>
                    <label htmlFor="topic-statement">研究问题</label>
                    {dictation('statement', '研究问题', 'statement')}
                  </div>
                  <textarea
                    id="topic-statement"
                    name="statement"
                    value={draft.statement}
                    readOnly={thinking || listening}
                    onChange={(e) => setDraft({ ...draft, statement: e.target.value })}
                    rows={advisor ? 8 : 4}
                    placeholder="描述要解决的问题、已知条件和研究边界…"
                    required
                  />
                </div>
                <div className="voice-field">
                  <div>
                    <label htmlFor="topic-criteria">
                      验收标准 <small>{persistent ? '持续推理必填' : '选填'}</small>
                    </label>
                    {dictation('criteria', '验收标准', 'criteria')}
                  </div>
                  <textarea
                    id="topic-criteria"
                    name="criteria"
                    value={draft.criteria}
                    readOnly={thinking || listening}
                    onChange={(e) => setDraft({ ...draft, criteria: e.target.value })}
                    required={persistent}
                    rows={advisor ? 6 : 2}
                    placeholder="每行一条可验证的标准"
                  />
                  {!advisor && <small>普通话听写由浏览器处理，可能使用在线语音服务。</small>}
                </div>
                {defaults === undefined ? (
                  <small>正在读取本机模型偏好…</small>
                ) : (
                  <fieldset
                    disabled={busy || thinking}
                    ref={modelArea}
                    className="model-preferences"
                    onChange={() => setNotice('')}
                  >
                    <div>
                      <h4>
                        <LockKeyhole size={14} /> 锁定模型
                        {defaults && <small>已载入本机默认配置</small>}
                      </h4>
                      {editor('')}
                      <small>运行中可手动切换模型。遇到错误会暂停并保留检查点，不自动切换。</small>
                    </div>
                    <details>
                      <summary>
                        按角色单独锁定模型{overrides.length ? '（' + overrides.length + '）' : ''}
                      </summary>
                      {Object.entries(roles).map(([key, name]) => (
                        <div key={key}>
                          <label className="check-line">
                            <input
                              type="checkbox"
                              checked={overrides.includes(key)}
                              onChange={(e) => {
                                if (!e.target.checked)
                                  setEfforts((current) => ({
                                    ...current,
                                    [key]: defaults?.role_overrides[key]
                                      ? defaults.role_overrides[key]!.reasoning_effort
                                      : 'medium',
                                  }))
                                setOverrides(
                                  e.target.checked
                                    ? [...overrides, key]
                                    : overrides.filter((k) => k !== key),
                                )
                              }}
                            />
                            {name}
                          </label>
                          {overrides.includes(key) && editor(key)}
                        </div>
                      ))}
                    </details>
                    <div className="model-save">
                      <label className="check-line">
                        <input
                          type="checkbox"
                          checked={remember}
                          onChange={(e) => setRemember(e.target.checked)}
                        />
                        创建后记住模型和角色设置
                      </label>
                      <button
                        className="ar-btn"
                        type="button"
                        onClick={(e) => saveNow(e.currentTarget.form!)}
                      >
                        立即设为默认
                      </button>
                    </div>
                    {notice && <small role="status">{notice}</small>}
                  </fieldset>
                )}
                <BudgetFields />
                <label>
                  编排架构
                  <select name="architecture_mode" defaultValue="v2_hierarchical">
                    <option value="v2_hierarchical">V2 分层责任（推荐 · Plan B）</option>
                    <option value="v2_planner">V2 单一规划（Plan A）</option>
                    <option value="v1_legacy">V1 兼容模式</option>
                  </select>
                </label>
                <label className="check-line">
                  <input type="checkbox" name="cross_direction_matching" />
                  启用受限跨方向线索匹配（仅建议，不产生硬等待）
                </label>
                <label className="check-line">
                  <input type="checkbox" name="machine_hard_cap" />
                  启用全机跨项目预算预留账本（MachineLedger）
                </label>
                <label className="check-line">
                  <input type="checkbox" name="exa" />
                  允许文献调研子代理将检索词发至 Exa 联网检索
                </label>
                <small>
                  不勾选时只调研本地文献。研究开始后，有可用来源时才会调用调研模型，使用其额度。
                </small>
              </>
            ) : mode === 'open' ? (
              <label>
                本机 .arproj 文件夹路径
                <input
                  autoFocus
                  name="path"
                  required
                  placeholder="D:/ResearchVaults/topic.arproj"
                />
              </label>
            ) : (
              <label>
                选择包含单个 .arproj 文件夹的 ZIP 文件
                <input type="file" ref={file} name="file" required accept=".zip" />
              </label>
            )}
            {error && (
              <div role="alert" className="ar-error">
                {error}
              </div>
            )}
          </div>
        </div>
        <footer>
          {mode === 'new' && (
            <div className="copy-slot">
              <CopyDraft draft={draft} />
            </div>
          )}
          <button className="ar-btn" type="button" disabled={busy || thinking} onClick={close}>
            取消
          </button>
          <button
            className="ar-btn accent"
            disabled={busy || thinking || listening || defaults === undefined}
          >
            {busy
              ? '处理中…'
              : {
                  new: advisor ? '确认创建课题' : '创建课题',
                  open: '打开项目',
                  import: '导入项目',
                }[mode]}
            <ArrowRight size={15} />
          </button>
        </footer>
      </form>
    </div>
  )
}

function Diagram() {
  const nodes = [
    [48, 101],
    [138, 58],
    [138, 144],
    [233, 27],
    [233, 92],
    [233, 158],
    [324, 62],
    [324, 133],
    [408, 94],
  ]
  return (
    <svg className="launcher-art" viewBox="0 0 454 194" fill="none" aria-hidden="true">
      <defs>
        <pattern id="grid" width="16" height="16" patternUnits="userSpaceOnUse">
          <circle cx="4" cy="4" r="1" fill="#a8a4ec" opacity=".48" />
        </pattern>
      </defs>
      <rect width="100%" height="100%" fill="url(#grid)" />
      {[
        [0, 1],
        [0, 2],
        [1, 3],
        [1, 4],
        [2, 4],
        [2, 5],
        [3, 6],
        [4, 6],
        [4, 7],
        [5, 7],
        [6, 8],
        [7, 8],
      ].map(([a, b], i) => {
        const [x, y] = nodes[a],
          [u, v] = nodes[b]
        return (
          <path
            key={i}
            d={
              'M' +
              x +
              ' ' +
              y +
              ' C' +
              (x + 48) +
              ' ' +
              y +
              ' ' +
              (u - 48) +
              ' ' +
              v +
              ' ' +
              u +
              ' ' +
              v
            }
            stroke={i % 3 === 1 ? '#b9b9e6' : '#8a83ec'}
            strokeWidth="1.6"
            strokeDasharray={i % 3 === 1 ? '4 4' : undefined}
          />
        )
      })}
      {nodes.map(([x, y], i) => (
        <g key={i} transform={'translate(' + x + ',' + y + ')'}>
          <circle r={i === 4 ? 26 : 15} fill={i === 4 ? '#dedaFF' : '#efefff'} opacity=".85" />
          <circle
            r={i === 4 ? 18 : 10}
            stroke={i === 8 ? '#24af96' : '#776deb'}
            fill={i === 4 ? '#5b50da' : 'white'}
            strokeWidth="1.6"
          />
          {i === 8 ? (
            <path d="m-4 0 3 3 5-6" stroke="#24af96" strokeWidth="2" />
          ) : i === 4 ? (
            <path d="M6 -9 H-6 L1 0 -6 9 H6" stroke="white" strokeWidth="2" />
          ) : (
            <circle r="3.4" fill="#766ee6" />
          )}
        </g>
      ))}
    </svg>
  )
}

export default function ProjectLauncher({ projects, active, choose, settings, doctor }: Props) {
  const [mode, setMode] = useState<Mode>(null)
  const actions = (
    <>
      <button className="ar-btn" onClick={() => setMode('open')}>
        <FolderOpen size={16} />
        打开文件夹
      </button>
      <button className="ar-btn" onClick={() => setMode('import')}>
        <ArchiveRestore size={16} />
        导入 ZIP
      </button>
    </>
  )
  return (
    <>
      <aside className="ar-sidebar">
        <button className="ar-brand" onClick={() => choose()}>
          <img src="/mark.svg" alt="" />
          AutoResearch
        </button>
        <button className="ar-btn accent create" onClick={() => setMode('new')}>
          <Plus size={17} />
          新建课题
        </button>
        <button className={'ar-nav ' + (!active ? 'selected' : '')} onClick={() => choose()}>
          <Layers3 size={17} />
          项目总览
        </button>
        <div className="side-title">
          研究项目 <span>{projects.length}</span>
        </div>
        <div className="side-projects">
          {projects.map((p) => (
            <button
              className={'ar-nav ' + (active === p.project_id ? 'selected' : '')}
              key={p.project_id}
              onClick={() => choose(p)}
            >
              <FolderKanban size={16} />
              <span>{p.name}</span>
              <i className={'dot ' + p.run_state.status} />
            </button>
          ))}
          {!projects.length && <p>还没有本机项目</p>}
        </div>
        <div className="side-bottom">
          {actions}
          <button className="ar-btn" onClick={settings}>
            <Settings2 size={16} />
            系统设置
          </button>
        </div>
      </aside>
      {!active && (
        <main className="launcher">
          <div className="ar-heading">
            <span>
              <Layers3 size={17} /> 项目总览
            </span>
            <button className="ar-btn" onClick={settings}>
              <i className={'dot ' + (doctor ? 'RUNNING' : '')} />
              {doctor ? '本机已连接' : '连接本机…'}
            </button>
          </div>
          <div className="launcher-content">
            <div className="intro">
              <section>
                <div className="eyebrow">
                  <Network size={15} />
                  本地研究工作台
                </div>
                <h1>{projects.length ? '继续研究' : '开始一项研究'}</h1>
                <p>
                  从一个问题出发，探索不同思路，
                  <br />
                  用可复现的实验与独立评审检验结论。
                </p>
                <button className="ar-btn accent" onClick={() => setMode('new')}>
                  <Plus size={17} />
                  新建课题
                </button>
              </section>
              <Diagram />
            </div>
            <header className="recent-title">
              <h2>
                本机项目 <small>{projects.length}</small>
              </h2>
              <div>{actions}</div>
            </header>
            <div className="project-tiles">
              {projects.map((p) => (
                <button className="project-tile" key={p.project_id} onClick={() => choose(p)}>
                  <div>
                    <FolderKanban size={19} color="#645ce0" />
                    <b>{p.name}</b>
                    <ChevronRight size={17} />
                  </div>
                  <p>{p.problem.statement}</p>
                  <div className="tile-tokens">
                    {tokens(p.usage)} · {p.usage?.calls ?? 0} 次调用
                  </div>
                  <footer>
                    <i className={'dot ' + p.run_state.status} />
                    {labels[p.run_state.status]}
                    <span>
                      {p.counts.branches} 个分支 · {p.counts.cards} 张卡片
                    </span>
                  </footer>
                </button>
              ))}
            </div>
            {!projects.length && (
              <button className="empty-projects" onClick={() => setMode('open')}>
                <FolderPlus size={25} />
                <b>打开已有研究项目</b>
                <span>选择本机的 .arproj 文件夹，或从其他设备导入便携包。</span>
              </button>
            )}
          </div>
        </main>
      )}
      {mode && <ProjectForm mode={mode} choose={choose} close={() => setMode(null)} />}
    </>
  )
}
