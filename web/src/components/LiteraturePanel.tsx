import { useEffect, useState } from 'react'
import { BookOpenCheck, ExternalLink } from 'lucide-react'

import { api } from '../api'
import './literature.css'

type Source = {
  source_id: string
  origin: 'exa' | 'local'
  title: string
  uri: string
  section: string
  date: string | null
  excerpts: string[]
}
type Finding = {
  source_id: string
  kind: 'result' | 'barrier' | 'counterevidence'
  quote: string
  note: string
}
type Survey = {
  number: number
  created_at: string
  reason: 'initial' | 'gap' | 'sources'
  topics: { branch_id: string | null; title: string }[]
  pin: { model: string }
  queries: { query: string; web_status: string }[]
  sources: Source[]
  findings: Finding[]
}
type Page = { batches: Survey[]; before: number | null; online: boolean; local: boolean }
const reasons = { initial: '首次调研', gap: '分支补查', sources: '资料更新' }
const labels = { result: '已有结果', barrier: '已知障碍', counterevidence: '相反证据' }

function SourceNote({ source, notes }: { source: Source; notes: Finding[] }) {
  const link = source.origin === 'exa' && /^https?:\/\//i.test(source.uri)
  return (
    <article className="lit-source">
      <div className="lit-name">
        {link ? (
          <a href={source.uri} target="_blank" rel="noreferrer">
            {source.title} <ExternalLink size={12} />
          </a>
        ) : (
          <strong>{source.title}</strong>
        )}
        <small>
          {source.origin === 'local'
            ? '本地 · ' + source.section
            : source.date?.slice(0, 10) || 'Exa'}
        </small>
      </div>
      {notes.map((note, i) => (
        <div key={i}>
          <p>
            <b>{labels[note.kind]}</b>
            {note.note}
          </p>
          <blockquote>{note.quote}</blockquote>
        </div>
      ))}
      {!notes.length && <small>待查文献 · 暂无可引用的调研摘要</small>}
      {!!source.excerpts.length && (
        <details>
          <summary>查看检索片段</summary>
          {source.excerpts.map((x, i) => (
            <p key={i}>{x}</p>
          ))}
        </details>
      )}
    </article>
  )
}

export default function LiteraturePanel({
  projectId,
  revision,
  online,
}: {
  projectId: string
  revision: number
  online: boolean
}) {
  const [page, setPage] = useState<Page>()
  const [at, setAt] = useState<number | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    api<Page>(
      '/api/projects/' +
        encodeURIComponent(projectId) +
        '/literature' +
        (at ? '?before=' + at : ''),
      { signal: controller.signal },
    )
      .then((data) => {
        if (!controller.signal.aborted) {
          setPage(data)
          setError('')
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(String(e))
      })
    return () => controller.abort()
  }, [projectId, revision, at])
  const mode = [
    page?.local ? '本地文献' : '',
    page?.online ? (online ? 'Exa 联网' : 'Exa 未配置') : '',
  ]
    .filter(Boolean)
    .join(' + ')
  return (
    <section className="lit-panel">
      <div className="lit-head">
        <h3>
          <BookOpenCheck size={17} />
          文献调研
        </h3>
        <span>{mode}</span>
      </div>
      {error && <p role="alert">{error}</p>}
      {page && !page.batches.length && (
        <p>
          研究启动后，子代理会检索可用来源。遇到新问题、反例或资料更新时再补查。
          {!page.online ? '当前未启用联网检索，可在下方上传资料。' : ''}
        </p>
      )}
      {!!page?.batches.length && (
        <p>摘要附有匹配的原文片段，仍需核查完整文献。调研线索不会自动晋级为已验证成果。</p>
      )}
      {page?.batches.map((batch, i) => (
        <details className="lit-batch" key={batch.number} open={i === 0}>
          <summary>
            第 {batch.number} 轮 · {reasons[batch.reason]} · {batch.sources.length} 条来源 ·{' '}
            {batch.findings.length} 条线索
          </summary>
          <small>
            {new Date(batch.created_at).toLocaleString('zh-CN')} · {batch.pin.model}
          </small>
          {batch.topics.map((t, i) => (
            <p key={i}>
              {t.branch_id} · {t.title}
            </p>
          ))}
          <div className="lit-queries">
            {batch.queries.map((q) => (
              <span key={q.query}>
                {q.query}
                {!['disabled', 'ok'].includes(q.web_status) && ' · ' + q.web_status}
              </span>
            ))}
          </div>
          {!batch.sources.length && <p>本轮未检索到可用来源。</p>}
          {batch.sources.map((s) => (
            <SourceNote
              key={s.source_id}
              source={s}
              notes={batch.findings.filter((note) => note.source_id === s.source_id)}
            />
          ))}
        </details>
      ))}
      <div className="lit-pages">
        {at && (
          <button type="button" onClick={() => setAt(null)}>
            回到最新
          </button>
        )}
        {page?.before && (
          <button type="button" onClick={() => setAt(page.before)}>
            更早的调研
          </button>
        )}
      </div>
    </section>
  )
}
