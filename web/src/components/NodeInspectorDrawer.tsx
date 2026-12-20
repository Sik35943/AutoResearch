import { useEffect, useRef, useState } from 'react'
import {
  ChevronRight,
  CircleAlert,
  FileCode2,
  GitBranch,
  Images,
  LoaderCircle,
  NotebookPen,
  RefreshCw,
  Terminal,
  X,
} from 'lucide-react'
import { api } from '../api'
import type { NodeDetail, ResearchEvent } from '../types'
import { StatusBadge, moveLabel } from './Graph'
import Markdown, { Gallery } from './Markdown'
import './inspector.css'

type Props = {
  projectId: string
  branchId: string
  onClose: () => void
  revision: number
}

function RunLog({ event }: { event: ResearchEvent }) {
  const { stdout, stderr, timed_out, script_sha256, exit_code } = event.payload
  return (
    <details className="node-fold">
      <summary>
        <ChevronRight size={14} />
        <time dateTime={event.timestamp}>{new Date(event.timestamp).toLocaleTimeString()}</time>
        <code className="node-ellipsis">{String(script_sha256 || '').slice(0, 12)}</code>
        <span className={exit_code === 0 ? 'node-pass' : 'node-fail'}>
          {timed_out ? '超时' : '退出码 ' + String(exit_code)}
        </span>
      </summary>
      <div className="node-console">
        <small>stdout</small>
        <pre>{String(stdout || '无输出')}</pre>
        <small>stderr</small>
        <pre>{String(stderr || '无错误输出')}</pre>
        <small>SHA-256</small>
        <pre>{String(script_sha256 || '未记录')}</pre>
      </div>
    </details>
  )
}

function BranchContent({ data, projectId }: { data: NodeDetail; projectId: string }) {
  const { branch, notes, scripts, blobs, logs } = data
  const runs = logs.filter((log) => log.event_type === 'SANDBOX_RUN').reverse()
  const events = logs.filter((log) => log.event_type !== 'SANDBOX_RUN').reverse()
  const parents = [...new Set([branch.parent_id, ...branch.merged_from].filter(Boolean))]
  return (
    <>
      <section className="node-summary">
        <div className="node-kind">
          <StatusBadge status={branch.status} />
          <span>{moveLabel(branch.epistemic_move)}</span>
          <span>{branch.niche_tag}</span>
        </div>
        <h2>{branch.title}</h2>
        {branch.blocked_by_want_id && (
          <p className="node-wait">等待补全 {branch.blocked_by_want_id}</p>
        )}
        {parents.length > 0 && <p>来源分支　{parents.join(' · ')}</p>}
        {branch.provenance_model && (
          <p>
            {branch.provenance_backend} / {branch.provenance_model}
          </p>
        )}
        <div className="node-metrics">
          <span>
            访问 <b>{branch.ucb_visits}</b>
          </span>
          <span>
            UCB 均值 <b>{branch.ucb_value.toFixed(2)}</b>
          </span>
          <span>
            优先级 <b>{branch.priority_score.toFixed(2)}</b>
          </span>
        </div>
      </section>
      <section>
        <h3>
          <NotebookPen size={16} />
          研究假设
        </h3>
        <Markdown projectId={projectId}>{branch.hypothesis}</Markdown>
        <h3>
          推导笔记 <small>L0 · 私有草稿</small>
        </h3>
        {branch.status === 'INTERRUPTED' && (
          <p className="node-notice">本步已中断，草稿尚未提交至黑板。</p>
        )}
        {notes || branch.summary ? (
          <Markdown projectId={projectId}>{notes || branch.summary || ''}</Markdown>
        ) : (
          <p className="node-muted">暂无推导笔记</p>
        )}
      </section>
      {!!data.reports?.length && (
        <section>
          <h3>
            <NotebookPen size={16} />
            原始研究报告 <small>L0 · 未经独立验证</small>
          </h3>
          {data.reports.map((report, i) => (
            <details key={report.uri} open={i === 0}>
              <summary>
                {new Date(report.timestamp).toLocaleString()} · {report.role}
              </summary>
              <Markdown projectId={projectId}>{report.content}</Markdown>
            </details>
          ))}
        </section>
      )}
      {blobs.length > 0 && (
        <section>
          <h3>
            <Images size={16} />
            图表与文件 <small>{blobs.length}</small>
          </h3>
          <Gallery
            projectId={projectId}
            items={blobs.map((blob) => ({
              uri: blob.blob_uri,
              name: blob.filename,
              caption: blob.caption,
            }))}
          />
        </section>
      )}
      <section>
        <h3>
          <FileCode2 size={16} />
          复现脚本 <small>{scripts.length}</small>
        </h3>
        {!scripts.length && <p className="node-muted">暂无脚本</p>}
        {scripts.map((script) => (
          <details key={script.uri} className="node-fold">
            <summary title={script.uri}>
              <ChevronRight size={14} />
              <code className="node-ellipsis">{script.name}</code>
            </summary>
            <div className="node-console">
              <small>{script.uri}</small>
              <pre>{script.content}</pre>
            </div>
          </details>
        ))}
        <h3>
          <Terminal size={16} />
          沙箱记录 <small>{runs.length}</small>
        </h3>
        {!runs.length && <p className="node-muted">暂无沙箱记录</p>}
        {runs.map((event) => (
          <RunLog key={event.seq} event={event} />
        ))}
        {events.length > 0 && (
          <details className="node-fold node-history">
            <summary>
              <ChevronRight size={14} />
              分支事件 · {events.length}
            </summary>
            {events.map((event) => (
              <details key={event.seq} className="node-fold">
                <summary>
                  <ChevronRight size={14} />
                  <time dateTime={event.timestamp}>
                    {new Date(event.timestamp).toLocaleTimeString()}
                  </time>
                  <code className="node-ellipsis">{event.event_type}</code>
                </summary>
                <div className="node-console">
                  <pre>{JSON.stringify(event.payload, null, 2)}</pre>
                </div>
              </details>
            ))}
          </details>
        )}
      </section>
    </>
  )
}

function Inspector({ projectId, branchId, revision, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [data, setData] = useState<NodeDetail>()
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    const url =
      '/api/projects/' + encodeURIComponent(projectId) + '/branches/' + encodeURIComponent(branchId)
    api<NodeDetail>(url, { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return
        setData(result)
        setError('')
      })
      .catch((err) => {
        if (!controller.signal.aborted)
          setError(err instanceof Error ? err.message : '读取分支时出错')
      })
    return () => controller.abort()
  }, [projectId, branchId, revision, retry])

  return (
    <dialog
      ref={dialog}
      className="node-inspector"
      aria-labelledby="node-label"
      onCancel={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="node-pane">
        <header>
          <GitBranch size={17} />
          <strong id="node-label">分支详情</strong>
          <code className="node-ellipsis">{branchId}</code>
          <button type="button" aria-label="关闭分支详情" onClick={onClose}>
            <X size={18} />
          </button>
        </header>
        <div className="node-scroll">
          {error && (
            <div role="alert" className="node-load node-fail">
              <CircleAlert size={17} />
              {error}
              <button
                type="button"
                onClick={() => {
                  setError('')
                  setRetry((n) => n + 1)
                }}
              >
                <RefreshCw size={14} />
                重试
              </button>
            </div>
          )}
          {data && <BranchContent projectId={projectId} data={data} />}
          {!error && !data && (
            <div className="node-load" role="status">
              <LoaderCircle size={17} />
              正在读取分支…
            </div>
          )}
        </div>
      </div>
    </dialog>
  )
}

export default function NodeInspectorDrawer(props: Props) {
  // Remount the entire drawer before fetching a different project or branch.
  return <Inspector key={props.projectId + '/' + props.branchId} {...props} />
}
