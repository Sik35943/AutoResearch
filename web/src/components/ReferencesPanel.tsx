import { useEffect, useRef, useState } from 'react'
import {
  CheckCircle2,
  FileText,
  Globe2,
  Library,
  RefreshCw,
  Search,
  UploadCloud,
  X,
} from 'lucide-react'
import { api } from '../api'
import type { Doctor } from '../types'
import './utilities.css'
import LiteraturePanel from './LiteraturePanel'

type Props = { projectId: string; doctor: Doctor | null; revision: number }
type Results = {
  documents: {
    id: string
    filename: string
    file_uri: string
    page_count: number
    indexed_at: string
  }[]
  hits: { doc_id: string; filename: string; section_label: string; content: string }[]
}

export default function ReferencesPanel(props: Props) {
  return <LibraryView key={props.projectId} {...props} />
}

function LibraryView({ projectId, doctor, revision }: Props) {
  const endpoint = `/api/projects/${encodeURIComponent(projectId)}/references`
  const picker = useRef<HTMLInputElement>(null)
  const [result, setResult] = useState<Results>()
  const [search, setSearch] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [busy, setBusy] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [uploadError, setUploadError] = useState('')
  const query = search.trim()
  const online = doctor?.tools.exa

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setBusy(true)
    const timer = window.setTimeout(
      async () => {
        try {
          const data = await api<Results>(`${endpoint}?q=${encodeURIComponent(query)}`, { signal })
          if (!signal.aborted) {
            setResult(data)
            setError('')
          }
        } catch (e) {
          if (!signal.aborted) setError(String(e))
        } finally {
          if (!signal.aborted) setBusy(false)
        }
      },
      query ? 260 : 0,
    )
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [endpoint, refresh, revision, query])

  async function upload(files: File[]) {
    if (progress || !files.length) return
    const failures: string[] = []
    setUploadError('')
    for (const [i, file] of files.entries()) {
      setProgress(`正在索引 ${i + 1} / ${files.length} · ${file.name}`)
      try {
        if (!/\.(pdf|tex|md|txt)$/i.test(file.name)) throw new Error('不支持此文件类型')
        const body = new FormData()
        body.append('file', file)
        await api<Results>(endpoint + '/upload', { method: 'POST', body })
      } catch (e) {
        failures.push(`${file.name} · ${String(e)}`)
      }
    }
    setProgress('')
    setUploadError(failures.join('\n'))
    setRefresh((n) => n + 1)
  }

  const docs = result?.documents ?? []
  return (
    <section className="ar-util">
      <div className="ar-library">
        <header className="ar-util-title">
          <h2>参考文献</h2>
          <span
            className={online ? 'ar-tag ready' : 'ar-tag'}
            title={String(doctor?.tools.exa_status || '')}
          >
            <Globe2 size={14} /> Exa {doctor ? (online ? '已配置' : '未配置') : '检测中'}
          </span>
        </header>
        <LiteraturePanel projectId={projectId} revision={revision} online={Boolean(online)} />
        <input
          type="file"
          accept=".pdf,.tex,.md,.txt"
          hidden
          multiple
          ref={picker}
          onChange={(e) => {
            void upload(Array.from(e.target.files ?? []))
            e.target.value = ''
          }}
        />
        <button
          type="button"
          className={dragging ? 'ar-drop active' : 'ar-drop'}
          disabled={Boolean(progress)}
          onClick={() => picker.current?.click()}
          onDragOver={(e) => {
            e.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault()
            setDragging(false)
            void upload(Array.from(e.dataTransfer.files))
          }}
        >
          <span className="ar-illustration">
            <UploadCloud size={24} />
          </span>
          <span aria-live="polite">
            {progress || (
              <>
                拖放文献到这里，或<b>选择文件</b>
              </>
            )}
          </span>
          <small>PDF、TeX、Markdown 和 TXT 文件会自动加入本项目的全文索引</small>
        </button>
        {uploadError && (
          <p role="alert" className="ar-failure">
            {uploadError}
          </p>
        )}
        <div className="ar-row">
          <div className="ar-query">
            <Search size={17} />
            <input
              aria-label="检索本项目全文"
              placeholder="检索本项目的文献正文…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            {search && (
              <button className="ar-icon" aria-label="清空检索" onClick={() => setSearch('')}>
                <X size={16} />
              </button>
            )}
          </div>
          <button
            type="button"
            className="ar-btn"
            onClick={() => setRefresh((n) => n + 1)}
            disabled={busy}
          >
            <RefreshCw size={15} />
            刷新
          </button>
        </div>
        {error && (
          <p role="alert" className="ar-failure">
            {error}
          </p>
        )}
        <div aria-busy={busy} className="ar-document-list">
          <h3>
            <Library size={16} />
            {query ? '匹配段落' : '已索引文献'}
            <span aria-live="polite">
              {busy ? '检索中…' : query ? result?.hits.length : docs.length}
            </span>
          </h3>
          {query
            ? result?.hits.map((hit, i) => (
                <article className="ar-match" key={hit.doc_id + i}>
                  <strong>{hit.filename}</strong>
                  <small>{hit.section_label}</small>
                  <p>{hit.content}</p>
                </article>
              ))
            : docs.map((doc) => (
                <div key={doc.id} className="ar-document">
                  <FileText size={19} />
                  <div title={doc.file_uri}>
                    <strong>{doc.filename}</strong>
                    <small>
                      {doc.filename.toLowerCase().endsWith('.pdf') && `${doc.page_count} 页 · `}
                      {new Date(doc.indexed_at).toLocaleString('zh-CN')}
                    </small>
                  </div>
                  <span className="ar-tag ready">
                    <CheckCircle2 size={13} />
                    已索引
                  </span>
                </div>
              ))}
          {!busy && !error && !(query ? result?.hits.length : docs.length) && (
            <p className="ar-empty">
              {query
                ? '没有匹配的段落，试试其他关键词。'
                : '上传文献后，可以在这里检索原文和出处。'}
            </p>
          )}
        </div>
      </div>
    </section>
  )
}
