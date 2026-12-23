import { useEffect, useRef, useState, type FormEvent } from 'react'
import { createPortal } from 'react-dom'
import {
  Activity,
  Check,
  ChevronDown,
  Cpu,
  Download,
  ExternalLink,
  GitFork,
  HardDrive,
  LoaderCircle,
  RefreshCw,
  Settings2,
  Terminal,
  X,
} from 'lucide-react'
import { api } from '../api'
import type { Doctor } from '../types'
import './utilities.css'

type Props = { doctor: Doctor | null; onClose: () => void; onSaved: () => void }
type CLI = { binary: string; auth_mode: string }
type Config = {
  default_workspace_dir: string
  backends: {
    codex_cli: CLI
    agy_cli: CLI
    http_api: { protocol: string; base_url: string; api_key_env: string }
  }
  tools: {
    exa_api_key_env: string
    sandbox_mode: string
    docker_image: string
    max_parallel_workers: number
  }
}
const backends = { codex_cli: 'Codex CLI', agy_cli: 'Antigravity CLI', http_api: 'HTTP API' }
const tools = {
  python_sandbox: 'Python 沙箱',
  local_references: '全文索引',
  exa: 'Exa',
  docker: 'Docker',
  lean4: 'Lean 4',
  z3: 'Z3',
  latex: 'LaTeX',
}
const envPattern = '[A-Za-z_][A-Za-z0-9_]*'
const proofTools = {
  lean4: {
    purpose: '检查形式化证明',
    impact:
      '将通过 elan 下载完整的 Lean 4 稳定版工具链，保存在本机的 AutoResearch 工具目录。若缺少 elan，也会一并下载。请预留足够的磁盘空间。',
    manual: 'https://lean-lang.org/install/',
    guide: '安装后，请确认在终端能运行 lean --version。',
  },
  z3: {
    purpose: '求解约束并搜索反例',
    impact: '通过 uv 下载 z3-solver，安装到本机的 AutoResearch 工具目录。',
    manual: 'https://pypi.org/project/z3-solver/',
    guide: '请在运行工作台的 Python 环境中安装 z3-solver。',
  },
  latex: {
    purpose: '将 LaTeX 论文编译为 PDF',
    impact:
      '下载官方单文件 Tectonic 编译器（经 SHA-256 校验，按需自动获取宏包），保存在本机的 AutoResearch 工具目录。无需编译器也可生成 .tex 源文件。',
    manual: 'https://tectonic-typesetting.github.io/',
    guide: '请安装 Tectonic、XeLaTeX 或 pdfLaTeX，并确保在终端可直接调用。',
  },
}
type ProofTool = keyof typeof proofTools
const proofKeys = Object.keys(proofTools) as ProofTool[]

type ProbeProps = {
  report: Doctor
  installing: ProofTool | null
  disabled: boolean
  onInstall: (key: ProofTool) => void
}
function Probe({ report, installing, disabled, onInstall }: ProbeProps) {
  const missing = proofKeys.filter((key) => !report.tools[key])
  const exaMcp = report.tools.exa_source === 'exa_mcp'
  return (
    <>
      <section className="ar-hardware">
        <Cpu size={20} />
        <div>
          <strong>
            {report.cpu} · {report.cpu_count} 逻辑核心
          </strong>
          <small>
            {report.os} · {report.gpu}
          </small>
        </div>
      </section>
      <h3>模型后端</h3>
      {Object.entries(backends).map(([key, name]) => {
        const item = report.backends[key]
        const detail = item?.version || item?.detail || item?.reason
        return (
          <div className="ar-status-row" key={key}>
            <div>
              <strong>{name}</strong>
              {detail && <small>{detail}</small>}
            </div>
            <span className={item?.available ? 'ar-tag ready' : 'ar-tag'}>
              {item?.available ? '可用' : '未就绪'}
            </span>
          </div>
        )
      })}
      <h3>研究工具</h3>
      <div className="ar-probe-list">
        {Object.entries(tools).map(([key, name]) => {
          const ok = Boolean(report.tools[key])
          if (!ok && key in proofTools) return null
          let status = ok ? '可用' : '未就绪'
          if (key === 'latex' && ok) status = String(report.tools.latex_compiler)
          if (key === 'exa') status = ok ? '已配置' : exaMcp ? '密钥无法读取' : '未配置'
          return (
            <span key={key} className={ok ? 'ar-tag ready' : 'ar-tag'}>
              {name} · {status}
            </span>
          )
        })}
      </div>
      {report.tools.exa ? (
        <p>
          Exa 使用{exaMcp ? '当前 Windows 账户的 Exa MCP 加密密钥' : '环境变量中的密钥'}。
          检测时未联网验证。
        </p>
      ) : exaMcp ? (
        <p>
          无法读取 Exa MCP 密钥。请使用保存密钥时的 Windows 账户，或设置 EXA_API_KEY 后重启工作台。
        </p>
      ) : (
        <p>未找到 Exa 密钥。请在“后端与检索”核对环境变量名，设置变量值后重启工作台。</p>
      )}
      {!report.tools.docker && (
        <p>
          容器沙箱需要{' '}
          <a
            className="ar-link"
            href="https://docs.docker.com/get-started/get-docker/"
            target="_blank"
            rel="noreferrer"
          >
            安装 Docker <ExternalLink size={12} />
          </a>
          ，也可以在“存储与沙箱”选择本机虚拟环境。
        </p>
      )}
      {missing.length > 0 && (
        <section className="ar-tool-options">
          <p>以下工具尚未就绪，工作台不会自动安装。仅需 Python 验证时可跳过。</p>
          {missing.map((key) => {
            const tool = proofTools[key]
            const supported = report.tools[key + '_installable'] === true
            const active = installing === key
            return (
              <details
                key={key}
                onToggle={(e) => {
                  if (e.currentTarget.open) e.currentTarget.scrollIntoView({ block: 'nearest' })
                }}
              >
                <summary>
                  <strong>{tools[key]}</strong>
                  <small>{tool.purpose}</small>
                  <span>
                    {active ? '安装中…' : supported ? '安装选项' : '手动安装'}
                    <ChevronDown size={15} />
                  </span>
                </summary>
                <p>{supported ? tool.impact : tool.guide + ' 完成后请重新检测。'}</p>
                <div className="ar-tool-actions">
                  <a className="ar-link" href={tool.manual} target="_blank" rel="noreferrer">
                    官方安装说明 <ExternalLink size={12} />
                  </a>
                  {supported && (
                    <button
                      className="ar-btn primary"
                      type="button"
                      disabled={disabled}
                      onClick={() => onInstall(key)}
                    >
                      {active ? (
                        <LoaderCircle className="animate-spin" size={14} />
                      ) : (
                        <Download size={14} />
                      )}
                      {active ? '安装并检测中…' : '确认安装 ' + tools[key]}
                    </button>
                  )}
                </div>
              </details>
            )
          })}
        </section>
      )}
    </>
  )
}

function BackendSettings({ config }: { config: Config }) {
  const http = config.backends.http_api
  return (
    <>
      {(['codex_cli', 'agy_cli'] as const).map((key) => (
        <div key={key}>
          <h3>{backends[key]}</h3>
          <div className="ar-form-grid">
            <label>
              可执行文件
              <input required name={key} defaultValue={config.backends[key].binary} />
            </label>
            <label>
              身份验证
              <select name={key + '_auth'} defaultValue={config.backends[key].auth_mode}>
                <option value="subscription">订阅账号</option>
                <option value="api_key">API 密钥</option>
              </select>
            </label>
          </div>
        </div>
      ))}
      <h3>HTTP API</h3>
      <div className="ar-form-grid">
        <label>
          基础 URL
          <input
            name="base"
            type="url"
            defaultValue={http.base_url}
            placeholder="https://api.openai.com/v1"
          />
        </label>
        <label>
          协议
          <select name="protocol" defaultValue={http.protocol}>
            <option value="openai">OpenAI 兼容</option>
            <option value="gemini">Gemini</option>
          </select>
        </label>
        <label>
          API 密钥环境变量名
          <input required name="httpEnv" defaultValue={http.api_key_env} pattern={envPattern} />
        </label>
        <label>
          Exa 密钥环境变量名
          <input
            required
            name="exaEnv"
            defaultValue={config.tools.exa_api_key_env}
            pattern={envPattern}
          />
        </label>
      </div>
      <p>这里只填环境变量名。请在启动工作台前设置变量值。</p>
      <p>
        Windows 上未设置 EXA_API_KEY 时，工作台会尝试读取本机 Exa MCP 的加密密钥。
        自定义变量名时只读取指定变量。
      </p>
    </>
  )
}

function ParallelSettings({ config }: { config: Config }) {
  const [workers, setWorkers] = useState(String(config.tools.max_parallel_workers))
  return (
    <>
      <h3>每个项目的并发分支上限</h3>
      <div className="ar-parallel-options">
        <input
          aria-label="并发分支上限"
          aria-describedby="ar-parallel-help"
          name="max_parallel_workers"
          type="number"
          min={1}
          max={128}
          step={1}
          required
          value={workers}
          onChange={(e) => setWorkers(e.target.value)}
        />
        {[1, 2, 4, 8].map((count) => (
          <button
            className="ar-btn"
            key={count}
            type="button"
            aria-pressed={Number(workers) === count}
            onClick={() => setWorkers(String(count))}
          >
            {count}
          </button>
        ))}
      </div>
      <p id="ar-parallel-help">可输入 1–128 的整数。并发越高，模型额度可能消耗得越快。</p>
      <p>
        保存后立即应用到本工作台运行中的每个项目。调高时，待执行的分支可立即补位。
        调低时，已开始的分支会完成当前步骤，空出名额后再启动新分支。
      </p>
    </>
  )
}

function StorageSettings({ config }: { config: Config }) {
  const [sandbox, setSandbox] = useState(config.tools.sandbox_mode)
  return (
    <>
      <h3>本机存储</h3>
      <label>
        默认项目目录
        <input required name="dir" defaultValue={config.default_workspace_dir} />
      </label>
      <p>仅用于新建项目和导入胶囊。更改后，已有项目会保留在原目录。</p>
      <h3>执行环境</h3>
      <div className="ar-form-grid">
        <label>
          Python 沙箱
          <select name="sandbox" value={sandbox} onChange={(e) => setSandbox(e.target.value)}>
            <option value="local_venv">本机虚拟环境</option>
            <option value="docker">Docker 容器</option>
          </select>
        </label>
      </div>
      <label hidden={sandbox !== 'docker'}>
        Docker 镜像
        <input
          required={sandbox === 'docker'}
          name="image"
          defaultValue={config.tools.docker_image}
        />
      </label>
      <p>
        {sandbox === 'docker'
          ? '请提前在本机准备镜像。容器禁用网络，挂载的共享黑板只允许读取。'
          : '本机环境限制运行时间和内存，适合可信脚本。需要更严格的隔离时，请使用 Docker。'}
      </p>
    </>
  )
}

export default function SettingsModal({ doctor, onClose, onSaved }: Props) {
  const modal = useRef<HTMLDialogElement>(null)
  const [config, setConfig] = useState<Config>()
  const [report, setReport] = useState<Doctor | null>(null)
  const [tab, setTab] = useState('doctor')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [checking, setChecking] = useState(false)
  const [installing, setInstalling] = useState<ProofTool | null>(null)
  const [notice, setNotice] = useState('')

  useEffect(() => {
    const dialog = modal.current!
    dialog.showModal()
    const controller = new AbortController()
    const { signal } = controller
    api<Config>('/api/system/config', { signal })
      .then(setConfig)
      .catch((e) => {
        if (!signal.aborted) setError(String(e))
      })
    return () => {
      controller.abort()
      dialog.close()
    }
  }, [])

  async function check() {
    setChecking(true)
    setError('')
    setNotice('')
    try {
      setReport(await api<Doctor>('/api/system/doctor'))
    } catch (e) {
      setError(String(e))
    } finally {
      setChecking(false)
    }
  }

  async function install(key: ProofTool) {
    if (installing || checking || saving) return
    setInstalling(key)
    setNotice('')
    setError('')
    try {
      const result = await api<{ installed: boolean }>('/api/system/tools/' + key + '/install', {
        method: 'POST',
        headers: { 'X-AutoResearch-Install': 'confirm' },
        body: JSON.stringify({ confirm: true }),
      })
      if (!result.installed) throw new Error(tools[key] + ' 安装未完成，请重新检测。')
      const updated = await api<Doctor>('/api/system/doctor')
      setReport(updated)
      onSaved()
      if (!updated.tools[key]) throw new Error(tools[key] + ' 安装后仍未就绪，请查看官方安装说明。')
      setNotice(tools[key] + ' 已安装并通过检测。')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setInstalling(null)
    }
  }

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!config || saving || installing) return
    const values = new FormData(e.currentTarget)
    const get = (key: string) => String(values.get(key) ?? '').trim()
    const cli = (key: string) => ({ binary: get(key), auth_mode: get(key + '_auth') })
    setSaving(true)
    setError('')
    try {
      const body = JSON.stringify({
        ...config,
        default_workspace_dir: get('dir'),
        backends: {
          codex_cli: cli('codex_cli'),
          agy_cli: cli('agy_cli'),
          http_api: {
            protocol: get('protocol'),
            base_url: get('base'),
            api_key_env: get('httpEnv'),
          },
        },
        tools: {
          exa_api_key_env: get('exaEnv'),
          sandbox_mode: get('sandbox'),
          docker_image: get('image') || config.tools.docker_image,
          max_parallel_workers: Number(get('max_parallel_workers')),
        },
      })
      await api<Config>('/api/system/config', { method: 'PUT', body })
      onSaved()
      onClose()
    } catch (err) {
      setError(String(err))
    } finally {
      setSaving(false)
    }
  }

  const current = report ?? doctor
  return createPortal(
    <dialog
      ref={modal}
      aria-labelledby="ar-settings-title"
      className="ar-settings"
      onCancel={(e) => {
        e.preventDefault()
        if (!saving) onClose()
      }}
    >
      <form onSubmit={save}>
        <header className="ar-util-title">
          <h2 id="ar-settings-title">
            <Settings2 size={19} />
            系统设置
          </h2>
          <button
            type="button"
            className="ar-icon"
            disabled={saving}
            onClick={onClose}
            aria-label="关闭设置"
          >
            <X size={19} />
          </button>
        </header>
        <nav aria-label="设置页面">
          <button type="button" aria-pressed={tab === 'doctor'} onClick={() => setTab('doctor')}>
            <Activity size={16} />
            系统检测
          </button>
          <button type="button" aria-pressed={tab === 'model'} onClick={() => setTab('model')}>
            <Terminal size={16} />
            后端与检索
          </button>
          <button
            type="button"
            aria-pressed={tab === 'parallel'}
            onClick={() => setTab('parallel')}
          >
            <GitFork size={16} />
            分支并发
          </button>
          <button type="button" aria-pressed={tab === 'storage'} onClick={() => setTab('storage')}>
            <HardDrive size={16} />
            存储与沙箱
          </button>
        </nav>
        <div className="ar-settings-scroll">
          {tab === 'doctor' &&
            (current ? (
              <Probe
                report={current}
                installing={installing}
                disabled={checking || saving || Boolean(installing)}
                onInstall={install}
              />
            ) : (
              <p>正在检测本机环境…</p>
            ))}
          {config ? (
            <>
              <div hidden={tab !== 'model'} onInvalid={() => setTab('model')}>
                <BackendSettings config={config} />
              </div>
              <div hidden={tab !== 'parallel'} onInvalid={() => setTab('parallel')}>
                <ParallelSettings config={config} />
              </div>
              <div hidden={tab !== 'storage'} onInvalid={() => setTab('storage')}>
                <StorageSettings config={config} />
              </div>
            </>
          ) : (
            tab !== 'doctor' && <p>正在读取本机配置…</p>
          )}
        </div>
        {(installing || notice) && (
          <div className="ar-install-status" role="status">
            {installing ? (
              <>
                <LoaderCircle size={14} className="animate-spin" />
                正在安装并检测 {tools[installing]}，关闭窗口后安装仍会继续。
              </>
            ) : (
              <>
                <Check size={14} />
                {notice}
              </>
            )}
          </div>
        )}
        {error && (
          <p className="ar-failure" role="alert">
            {error}
          </p>
        )}
        <footer>
          {tab === 'doctor' && (
            <button
              type="button"
              className="ar-btn"
              disabled={checking || Boolean(installing)}
              onClick={() => void check()}
            >
              <RefreshCw size={15} />
              {checking ? '检测中…' : '重新检测'}
            </button>
          )}
          <button type="button" className="ar-btn" disabled={saving} onClick={onClose}>
            {installing ? '关闭' : '取消'}
          </button>
          <button
            type="submit"
            className="ar-btn primary"
            disabled={saving || !config || Boolean(installing)}
          >
            <Check size={15} />
            {saving ? '保存中…' : '保存设置'}
          </button>
        </footer>
      </form>
    </dialog>,
    document.body,
  )
}
