import { useEffect, useMemo, useState } from 'react'
import {
  ArrowUpRight,
  BookOpen,
  Boxes,
  Code2,
  GitBranch,
  Lightbulb,
  List,
  Network,
  ShieldCheck,
  Target,
  TriangleAlert,
  X,
} from 'lucide-react'
import type { Board, Card, NodeDetail, Want } from '../types'
import { api } from '../api'
import Graph, { StatusBadge } from './Graph'
import Markdown, { Gallery } from './Markdown'

type Props = { projectId: string; board: Board; onSelect: (id: string) => void }
const tabs = {
  L2: ['L2 已验证', ShieldCheck, '通过沙箱与独立评审后，成果会出现在这里。'],
  L_NEG: ['L-Neg 障碍与反例', TriangleAlert, '被否决的主张和失败路线的分析会出现在这里。'],
  WANT: ['待解问题', Target, '当探索分支遇到阻碍时，可在这里查看具体缺口。'],
  L1: ['L1 猜想', Lightbulb, '尚待验证的观察和猜想会出现在这里。'],
} as const
type Tier = keyof typeof tabs
const relations: Record<string, string> = {
  USES: '引用',
  EXTENDS: '扩展',
  REFUTES: '反驳',
  SALVAGED_FROM: '提取自',
}

function Source({
  projectId,
  branchId,
  uri,
}: {
  projectId: string
  branchId: string
  uri: string
}) {
  const [open, setOpen] = useState(false)
  const [code, setCode] = useState<string>()
  useEffect(() => {
    if (!open) return
    const abort = new AbortController()
    api<NodeDetail>(
      '/api/projects/' +
        encodeURIComponent(projectId) +
        '/branches/' +
        encodeURIComponent(branchId),
      { signal: abort.signal },
    )
      .then((result) => setCode(result.scripts.find((s) => s.uri === uri)?.content ?? '脚本不存在'))
      .catch((error) => {
        if (!abort.signal.aborted) setCode(String(error))
      })
    return () => abort.abort()
  }, [projectId, branchId, uri, open])
  return (
    <details className="ar-source" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>
        <Code2 size={15} /> 复现脚本 <code title={uri}>{uri.split('/').pop()}</code>
      </summary>
      <pre>{code ?? '正在读取…'}</pre>
    </details>
  )
}

function Article({
  entry,
  projectId,
  board,
  onSelect,
  open,
}: Props & {
  entry: Card | Want
  open: (id: string) => void
}) {
  const card = 'tier' in entry ? entry : null
  const bid = 'tier' in entry ? entry.source_branch_id : entry.requester_branch_id
  const level = card?.tier ?? 'WANT'
  return (
    <article className="ar-article" data-tier={level} id={'ar-card-' + entry.id}>
      <header>
        <code>{entry.id}</code>
        <StatusBadge status={'tier' in entry ? entry.verification_status : entry.status} />
        {card && <span>{card.card_type}</span>}
      </header>
      <h3>{entry.title}</h3>
      <Markdown projectId={projectId}>
        {'tier' in entry ? entry.statement : entry.formal_gap}
      </Markdown>
      {card && (
        <>
          <h4>前提假设</h4>
          {card.assumptions.length ? (
            <ul>
              {card.assumptions.map((text, i) => (
                <li key={i}>
                  <Markdown projectId={projectId}>{text}</Markdown>
                </li>
              ))}
            </ul>
          ) : (
            <p>未列出额外假设</p>
          )}
          {card.scope_boundary && (
            <>
              <h4>适用范围</h4>
              <Markdown projectId={projectId}>{card.scope_boundary}</Markdown>
            </>
          )}
          <div className="ar-relations">
            {board.dependencies
              .filter((dep) => dep.card_id === card.id)
              .map((dep) => (
                <button
                  type="button"
                  key={dep.relation + dep.depends_on_id}
                  onClick={() => open(dep.depends_on_id)}
                >
                  {relations[dep.relation] ?? dep.relation} {dep.depends_on_id}{' '}
                  <ArrowUpRight size={12} />
                </button>
              ))}
          </div>
          <Gallery
            projectId={projectId}
            items={card.artifact_blob_uris.map((uri, i) => ({
              uri,
              name: '附件 ' + (i + 1) + '.' + uri.split('.').pop(),
            }))}
          />
          {card.repro_script_uri && bid && (
            <Source projectId={projectId} branchId={bid} uri={card.repro_script_uri} />
          )}
          {Object.keys(card.verification_evidence).length > 0 && (
            <details className="ar-source">
              <summary>
                <BookOpen size={15} /> 验证记录
              </summary>
              <pre>{JSON.stringify(card.verification_evidence, null, 2)}</pre>
            </details>
          )}
        </>
      )}
      {'formal_gap' in entry && (
        <>
          {entry.known_context && (
            <>
              <h4>已知条件</h4>
              <Markdown projectId={projectId}>{entry.known_context}</Markdown>
            </>
          )}
          <div className="ar-relations">
            {entry.keywords.map((word) => (
              <span key={word}>{word}</span>
            ))}
            {entry.satisfied_by_card_id && (
              <button type="button" onClick={() => open(entry.satisfied_by_card_id!)}>
                已由 {entry.satisfied_by_card_id} 满足 <ArrowUpRight size={12} />
              </button>
            )}
          </div>
        </>
      )}
      <footer>
        {card && (
          <span>
            <Boxes size={15} />
            {card.provenance_backend} / {card.provenance_model}
          </span>
        )}
        {bid && (
          <button type="button" onClick={() => onSelect(bid)}>
            <GitBranch size={14} />
            {bid}
            <ArrowUpRight size={13} />
          </button>
        )}
      </footer>
    </article>
  )
}

function BlackboardContent(props: Props) {
  const { board } = props
  const [tier, setTier] = useState<Tier>('L2')
  const [graph, setGraph] = useState(false)
  const [active, setActive] = useState('')
  const entries = useMemo(() => [...board.cards, ...board.wants], [board])
  const visible = (key: Tier) =>
    entries.filter((entry) => ('tier' in entry ? entry.tier : 'WANT') === key)
  const list = visible(tier)
  const selected = entries.find((entry) => entry.id === active)
  const graphItems = useMemo(
    () =>
      entries.map((entry) => ({
        id: entry.id,
        title: entry.title,
        label: tabs['tier' in entry ? entry.tier : 'WANT'][0],
        status: 'tier' in entry ? entry.verification_status : entry.status,
      })),
    [entries],
  )
  const links = useMemo(
    () => [
      ...board.dependencies.map((dep) => ({
        source: dep.depends_on_id,
        target: dep.card_id,
        relation: relations[dep.relation],
      })),
      ...board.wants.flatMap((w) =>
        w.satisfied_by_card_id
          ? [{ source: w.satisfied_by_card_id, target: w.id, relation: '满足' }]
          : [],
      ),
    ],
    [board],
  )
  function open(id: string) {
    if (graph) {
      setActive(id)
      return
    }
    const target = board.cards.find((card) => card.id === id)
    if (target) setTier(target.tier)
    requestAnimationFrame(() =>
      document.getElementById('ar-card-' + id)?.scrollIntoView({ block: 'nearest' }),
    )
  }
  return (
    <section className="ar-board">
      <div className="ar-board-nav">
        {graph ? (
          <strong>全部依赖关系 · {entries.length} 个节点</strong>
        ) : (
          (Object.keys(tabs) as Tier[]).map((key) => {
            const [name, Icon] = tabs[key]
            return (
              <button
                key={key}
                type="button"
                aria-pressed={tier === key}
                onClick={() => setTier(key)}
              >
                <Icon size={15} />
                {name}
                <span>{visible(key).length}</span>
              </button>
            )
          })
        )}
        <button
          type="button"
          className="ar-switch"
          onClick={() => {
            setGraph(!graph)
            setActive('')
          }}
        >
          {graph ? (
            <>
              <List size={15} />
              卡片列表
            </>
          ) : (
            <>
              <Network size={15} />
              依赖图
            </>
          )}
        </button>
      </div>
      {graph && entries.length ? (
        <div className="ar-board-graph">
          <Graph items={graphItems} links={links} onSelect={setActive} />
          {selected && (
            <aside className="ar-graph-info">
              <button type="button" onClick={() => setActive('')} aria-label="关闭卡片">
                <X size={18} />
              </button>
              <Article key={selected.id} {...props} entry={selected} open={open} />
            </aside>
          )}
        </div>
      ) : list.length ? (
        <div className="ar-board-list" key={tier}>
          {list.map((entry) => (
            <Article key={entry.id} {...props} entry={entry} open={open} />
          ))}
        </div>
      ) : (
        <div className="ar-board-empty">
          <Network size={30} />
          <strong>{graph ? '暂无依赖关系' : '暂无' + tabs[tier][0]}</strong>
          <p>{graph ? '黑板卡片会在这里组成依赖图。' : tabs[tier][2]}</p>
        </div>
      )}
    </section>
  )
}

export default function BlackboardView(props: Props) {
  return <BlackboardContent key={props.projectId} {...props} />
}
