import { useEffect, useState } from 'react'
import { Code2, Download, FileText, FilePenLine, Files, RefreshCw } from 'lucide-react'
import { api } from '../api'
import './utilities.css'

type Props = { projectId: string; revision: number; onGenerate: () => void; busy: boolean }
type Artifact = { name: string; uri: string; url: string; size: number }

function DownloadFile({ file }: { file: Artifact }) {
  return (
    <a
      className="ar-link"
      download={file.name}
      href={file.url + '?download=1'}
      title={file.uri}
      aria-label={'下载 ' + file.name}
    >
      <Download size={14} />
      {file.name}
    </a>
  )
}

function manuscriptName(group: string) {
  const stamp = /^manuscript_(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)\d*Z$/.exec(group)
  if (!stamp) return group || '其他文件'
  const [, year, month, day, hour, minute, second] = stamp
  return new Date(`${year}-${month}-${day}T${hour}:${minute}:${second}Z`).toLocaleString('zh-CN')
}

export default function ArtifactsPanel(props: Props) {
  return <Manuscripts key={props.projectId} {...props} />
}

function Manuscripts({ projectId, revision, onGenerate, busy }: Props) {
  const [files, setFiles] = useState<Artifact[]>()
  const [selected, setSelected] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    api<Artifact[]>(`/api/projects/${encodeURIComponent(projectId)}/artifacts`, { signal })
      .then((data) => {
        if (!signal.aborted) {
          setFiles(data)
          setError('')
        }
      })
      .catch((e) => {
        if (!signal.aborted) setError(String(e))
      })
    return () => controller.abort()
  }, [projectId, refresh, revision, busy])

  const groups = new Map<string, Artifact[]>()
  for (const file of files ?? []) {
    const path = file.uri.replace(/^capsule:\/\/artifacts\//, '').split('/')
    const key = path.length === 1 ? '' : path[0]
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key)!.push(file)
  }
  const keys = [...groups.keys()].sort().reverse()
  const active = selected !== null && groups.has(selected) ? selected : keys[0]
  const items = groups.get(active) ?? []
  const tex = items.find((x) => x.name === 'main.tex') ?? items.find((x) => /\.tex$/i.test(x.name))
  const pdf =
    items.find((x) => x.name === 'main.pdf') ??
    items.find((x) => /\.pdf$/i.test(x.name) && !x.uri.includes('/figures/'))
  const extra = items.filter((x) => x !== tex && x !== pdf)
  const [source, setSource] = useState('')

  useEffect(() => {
    setSource('')
    if (!tex) return
    const controller = new AbortController()
    const { signal } = controller
    fetch(tex.url, { signal })
      .then((r) => {
        if (!r.ok) throw new Error('无法载入源文件')
        return r.text()
      })
      .then((text) => {
        if (!signal.aborted) setSource(text || '空文件')
      })
      .catch((e) => {
        if (!signal.aborted) setSource(String(e))
      })
    return () => controller.abort()
  }, [tex?.url, tex?.size, refresh, busy])

  return (
    <section className="ar-util">
      <div className="ar-papers">
        <header className="ar-util-title">
          <h2>论文与附件</h2>
          <div className="ar-row">
            <button
              className="ar-icon"
              aria-label="刷新文件"
              title="刷新文件"
              onClick={() => setRefresh((n) => n + 1)}
            >
              <RefreshCw size={16} />
            </button>
            <button
              className="ar-btn primary"
              disabled={busy}
              onClick={() => {
                setSelected(null)
                onGenerate()
              }}
            >
              <FilePenLine size={16} />
              生成 LaTeX 论文
            </button>
          </div>
        </header>
        {error && (
          <p role="alert" className="ar-failure">
            {error}
          </p>
        )}
        {keys.length ? (
          <>
            <label className="ar-version">
              论文版本
              <select value={active} onChange={(e) => setSelected(e.target.value)}>
                {keys.map((key) => (
                  <option key={key} value={key}>
                    {manuscriptName(key)}
                  </option>
                ))}
              </select>
            </label>
            <div className="ar-preview">
              <section>
                <h3>
                  <Code2 size={16} />
                  源文件{tex && <DownloadFile file={tex} />}
                </h3>
                {tex ? (
                  <pre>{source || '读取中…'}</pre>
                ) : (
                  <div className="ar-empty">当前版本没有 TeX 源文件。</div>
                )}
              </section>
              <section>
                <h3>
                  <FileText size={16} />
                  PDF 预览{pdf && <DownloadFile file={pdf} />}
                </h3>
                {pdf ? (
                  <iframe title="论文 PDF" src={pdf.url} />
                ) : (
                  <div className="ar-empty">
                    当前版本还没有 PDF。请在系统设置中检查 LaTeX 编译器。
                  </div>
                )}
              </section>
            </div>
            {extra.length > 0 && (
              <div className="ar-files">
                <h3>
                  <Files size={16} />
                  其他文件
                </h3>
                {extra.map((file) => (
                  <DownloadFile key={file.uri} file={file} />
                ))}
              </div>
            )}
          </>
        ) : (
          !error && (
            <div className="ar-no-paper">
              <span className="ar-illustration">
                <FileText size={28} />
              </span>
              <h3>{files ? '暂无论文' : '正在读取文件…'}</h3>
              <p>
                论文代理会根据已验证的成果、图表和引用撰写 LaTeX
                源文件。检测到编译器后，还可以在这里预览 PDF。
              </p>
            </div>
          )
        )}
      </div>
    </section>
  )
}
