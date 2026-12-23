import { useState, useCallback, useEffect, useRef } from 'react'
import {
  BookOpen,
  ChevronRight,
  Download,
  Files,
  GitFork,
  PanelsTopLeft,
  Settings2,
  SquareTerminal,
  X,
  Network,
  LoaderCircle,
  MessagesSquare,
  ShieldCheck,
} from 'lucide-react'
import ResearchActivity, {
  CurrentWork,
  tokens,
  type ActivityPage,
} from './components/ResearchActivity'
import ProjectLauncher from './components/ProjectLauncher'
import TopControlBar, { activeRun } from './components/TopControlBar'
import SubscriptionQuota from './components/SubscriptionQuota'
import ExplorationTreeView from './components/ExplorationTreeView'
import NodeInspectorDrawer from './components/NodeInspectorDrawer'
import BlackboardView from './components/BlackboardView'
import ReferencesPanel from './components/ReferencesPanel'
import ArtifactsPanel from './components/ArtifactsPanel'
import SettingsModal from './components/SettingsModal'
import V2ControlPlaneView from './components/V2ControlPlaneView'
import { api, useEvents } from './api'
import type { Board, Doctor, Project, ResearchEvent, Tree } from './types'

const tabs = [
  { label: '探索树', Icon: GitFork },
  { label: '共享黑板', Icon: PanelsTopLeft },
  { label: '参考文献', Icon: BookOpen },
  { label: '研究产物', Icon: Files },
  { label: '研究动态', Icon: MessagesSquare },
  { label: '责任与证据', Icon: ShieldCheck },
]

function Workspace({
  project,
  home,
  doctor,
  settings,
  refresh,
}: {
  project: Project
  home: () => void
  doctor: Doctor | null
  settings: () => void
  refresh: () => void
}) {
  const id = project.project_id,
    base = '/api/projects/' + id
  const [tab, setTab] = useState(0),
    [node, setNode] = useState(''),
    [issue, setIssue] = useState('')
  const [activity, setActivity] = useState<ActivityPage>()
  const [focusCall, setFocusCall] = useState<number>()
  const [progressRev, setProgressRev] = useState(0)
  const progressTimer = useRef(0)
  const [tree, setTree] = useState<Tree>(),
    [board, setBoard] = useState<Board>({ cards: [], dependencies: [], wants: [] })
  const [rev, setRev] = useState(0),
    [pending, setPending] = useState(false),
    [writing, setWriting] = useState(false)
  const [showLogs, setShowLogs] = useState(false),
    [events, setEvents] = useState<ResearchEvent[]>([])
  const timer = useRef(0)
  const event = useCallback(
    (e: ResearchEvent) => {
      setEvents((ev) => [e, ...ev].slice(0, 160))
      if (e.event_type === 'AGENT_LOG') return
      if (e.event_type === 'AGENT_PROGRESS') {
        if (!progressTimer.current) {
          progressTimer.current = window.setTimeout(() => {
            setProgressRev((value) => value + 1)
            progressTimer.current = 0
          }, 400)
        }
        return
      }
      if (e.event_type === 'TASK_FAILED') setIssue(String(e.payload.message))
      if (e.event_type === 'MANUSCRIPT_STARTED') setWriting(true)
      if (
        ['MANUSCRIPT_READY', 'TASK_FAILED', 'RUN_HALTED_ON_ERROR', 'RUN_PAUSED'].includes(
          e.event_type,
        )
      )
        setWriting(false)
      if (!timer.current)
        timer.current = window.setTimeout(() => {
          setRev((x) => x + 1)
          timer.current = 0
          refresh()
        }, 180)
    },
    [refresh],
  )
  const online = useEvents(id, event)
  useEffect(
    () => () => {
      clearTimeout(timer.current)
      clearTimeout(progressTimer.current)
    },
    [],
  )
  useEffect(() => {
    if (tab !== 4) setFocusCall(undefined)
  }, [tab])
  useEffect(() => {
    const controller = new AbortController()
    api<ActivityPage>(base + '/activity', { signal: controller.signal })
      .then(setActivity)
      .catch((e) => {
        if (!controller.signal.aborted) setIssue(String(e))
      })
    return () => controller.abort()
  }, [base, rev, progressRev])
  useEffect(() => {
    const abort = new AbortController()
    const opts = { signal: abort.signal }
    Promise.all([api<Tree>(base + '/tree', opts), api<Board>(base + '/blackboard', opts)])
      .then(([t, b]) => {
        if (!abort.signal.aborted) {
          setTree(t)
          setBoard(b)
        }
      })
      .catch((e) => {
        if (!abort.signal.aborted) setIssue(String(e))
      })
    return () => abort.abort()
  }, [base, rev])
  const run = tree?.run_state || project.run_state
  const busy = pending || writing
  async function execute(action: string) {
    setPending(true)
    setIssue('')
    try {
      if (action === 'pack') {
        const response = await fetch(base + '/pack', { method: 'POST' })
        if (!response.ok) throw new Error((await response.json()).detail)
        const link = document.createElement('a')
        link.href = URL.createObjectURL(await response.blob())
        link.download = project.name + '.arproj.zip'
        link.click()
        setTimeout(() => URL.revokeObjectURL(link.href), 3000)
      } else {
        await api(base + '/' + action, { method: 'POST' })
        if (action === 'manuscript') setTab(3)
      }
      setRev((x) => x + 1)
    } catch (e) {
      setIssue(String(e))
    } finally {
      setPending(false)
    }
  }
  return (
    <main className="ar-workspace">
      <div className="ar-heading">
        <div className="breadcrumbs">
          <button onClick={home}>项目总览</button>
          <ChevronRight size={15} />
          <strong title={project.path}>{project.name}</strong>
        </div>
        <div className="workspace-actions">
          <SubscriptionQuota limits={run.limits ?? project.execution} />
          <button
            className="ar-btn usage-chip"
            title="查看项目累计用量和全部研究动态"
            onClick={() => setTab(4)}
          >
            {tokens(activity?.usage ?? project.usage)}
          </button>
          <button
            className="ar-btn"
            disabled={busy || activeRun(run)}
            onClick={() => execute('pack')}
          >
            <Download size={15} />
            导出项目
          </button>
          <button className="ar-icon" aria-label="系统设置" onClick={settings}>
            <Settings2 size={18} />
          </button>
        </div>
      </div>
      <TopControlBar
        project={project}
        branches={tree?.nodes ?? []}
        run={run}
        execute={execute}
        busy={busy}
        refresh={refresh}
      />
      {tab !== 4 && (
        <CurrentWork
          page={activity}
          open={(seq) => {
            setFocusCall(seq)
            setTab(4)
          }}
          running={activeRun(run) || writing}
        />
      )}
      {issue && (
        <div className="ar-error" role="alert">
          {issue}
          <button aria-label="关闭" onClick={() => setIssue('')}>
            <X size={15} />
          </button>
        </div>
      )}
      <nav className="ar-tabs">
        {tabs.map(({ label, Icon }, i) => (
          <button key={label} onClick={() => setTab(i)} aria-selected={i === tab}>
            <Icon size={16} />
            {label}
            {i === 0 && <small>{tree?.nodes.length ?? 0}</small>}
            {i === 1 && (
              <small title={board.cards.length + ' 张卡片 · ' + board.wants.length + ' 条问题'}>
                {board.cards.length + board.wants.length}
              </small>
            )}
          </button>
        ))}
        <div className="spacer" />
        {writing && (
          <span className="ar-status">
            <LoaderCircle size={14} className="animate-spin" />
            正在写作
          </span>
        )}
      </nav>
      <div className="ar-canvas">
        {tab === 0 &&
          (tree?.nodes.length ? (
            <ExplorationTreeView tree={tree} title={project.problem.title} onSelect={setNode} />
          ) : (
            <div className="ar-blank">
              <article>
                <div className="topic-icon">
                  {activeRun(run) ? <LoaderCircle className="animate-spin" /> : <Network />}
                </div>
                <h2>{project.problem.title}</h2>
                <p>{project.problem.statement}</p>
                {project.problem.success_criteria.map((c, i) => (
                  <p key={i}>· {c}</p>
                ))}
                <hr />
                <small>
                  {activeRun(run)
                    ? '正在整理初始公理、已知障碍与探索方向…'
                    : run.status === 'PAUSED_ON_ERROR'
                      ? '初始化未完成，尚未建立探索分支。可以查看上次调用记录。'
                      : '开始运行后，探索分支将在这里实时展开。'}
                </small>
                {activity?.usage.calls ? (
                  <button className="ar-btn" onClick={() => setTab(4)}>
                    <MessagesSquare size={15} />
                    查看研究动态
                  </button>
                ) : null}
                <button className="ar-btn" onClick={() => setTab(2)}>
                  <BookOpen size={15} />
                  管理参考文献
                </button>
              </article>
            </div>
          ))}
        {tab === 1 && <BlackboardView projectId={id} board={board} onSelect={setNode} />}
        {tab === 2 && <ReferencesPanel projectId={id} doctor={doctor} revision={rev} />}
        {tab === 3 && (
          <ArtifactsPanel
            projectId={id}
            revision={rev}
            busy={busy || activeRun(run) || run.status === 'PAUSED_ON_ERROR'}
            onGenerate={() => execute('manuscript')}
          />
        )}
        {tab === 4 && (
          <ResearchActivity
            focus={focusCall}
            project={project}
            page={activity}
            revision={rev + progressRev}
            running={activeRun(run) || writing}
            select={setNode}
          />
        )}
        {tab === 5 && <V2ControlPlaneView projectId={id} revision={rev} />}
      </div>
      {showLogs && (
        <section className="ar-events">
          {events.map((e) => (
            <div key={e.seq}>
              <time>{new Date(e.timestamp).toLocaleTimeString()}</time>
              <b>{e.event_type}</b> {e.branch_id} {e.actor_role} {JSON.stringify(e.payload)}
            </div>
          ))}
        </section>
      )}
      <footer className="ar-footer">
        <button onClick={() => setShowLogs(!showLogs)}>
          <SquareTerminal size={15} />
          事件日志 {showLogs ? '−' : '+'}
        </button>
        <button onClick={() => setTab(4)}>研究动态 · {activity?.usage.calls ?? 0} 次调用</button>
        <span className="spacer" />
        <i className={'dot ' + (online ? 'RUNNING' : '')} />
        {online ? '实时连接' : '正在重连'}
      </footer>
      {node && (
        <NodeInspectorDrawer
          projectId={id}
          branchId={node}
          onClose={() => setNode('')}
          revision={rev}
        />
      )}
    </main>
  )
}

export default function App() {
  const [projects, setProjects] = useState<Project[]>([]),
    [id, setId] = useState(''),
    [settings, setSettings] = useState(false)
  const [doctor, setDoctor] = useState<Doctor | null>(null),
    [error, setError] = useState('')
  const refresh = useCallback(() => {
    api<Project[]>('/api/projects')
      .then((x) => {
        setProjects(x)
        setError('')
      })
      .catch((e) => setError(String(e)))
  }, [])
  const diagnose = () => {
    api<Doctor>('/api/system/doctor')
      .then(setDoctor)
      .catch((e) => setError(String(e)))
  }
  useEffect(() => {
    refresh()
    diagnose()
  }, [refresh])
  useEffect(() => {
    const t = setInterval(refresh, 15000)
    return () => clearInterval(t)
  }, [refresh])
  function choose(p?: Project) {
    if (p) setProjects((old) => [p, ...old.filter((x) => x.project_id !== p.project_id)])
    setId(p?.project_id || '')
    refresh()
  }
  const current = projects.find((p) => p.project_id === id)
  return (
    <div className="ar-app">
      <ProjectLauncher
        projects={projects}
        active={current?.project_id || ''}
        choose={choose}
        settings={() => setSettings(true)}
        doctor={doctor}
      />
      {current && (
        <Workspace
          key={id}
          project={current}
          doctor={doctor}
          home={() => choose()}
          settings={() => setSettings(true)}
          refresh={refresh}
        />
      )}
      {settings && (
        <SettingsModal
          doctor={doctor}
          onClose={() => setSettings(false)}
          onSaved={() => {
            diagnose()
            refresh()
          }}
        />
      )}
      {error && (
        <button onClick={refresh} className="ar-error global-error">
          {error} · 重试
        </button>
      )}
    </div>
  )
}
