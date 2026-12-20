import { memo, useEffect, useMemo } from 'react'
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  useNodesState,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from '@xyflow/react'
import dagre from '@dagrejs/dagre'
import {
  ArrowUpRight,
  CircleDashed,
  CirclePause,
  CircleCheck,
  CircleAlert,
  Combine,
  FlaskConical,
  Layers,
  ListChecks,
  LockKeyhole,
  Network,
  OctagonX,
  PlayCircle,
  ShieldCheck,
  Sparkles,
  Waypoints,
  type LucideIcon,
} from 'lucide-react'
import '@xyflow/react/dist/style.css'
import './graph.css'

const moves: Record<string, [string, LucideIcon]> = {
  AXIOM_INIT: ['公理初始化', Sparkles],
  REFORMULATION: ['重新表述', Layers],
  TOY_PROBE: ['简化实验', FlaskConical],
  OBSTRUCTION_BREAK: ['障碍分析', Waypoints],
  DEEP_DERIVATION: ['深入推导', Network],
  SYNTHESIS: ['跨分支综合', Combine],
}

export const moveLabel = (move: string) => moves[move]?.[0] ?? move

const states: Record<string, [string, LucideIcon]> = {
  PENDING: ['待执行', CircleDashed],
  ACTIVE: ['探索中', PlayCircle],
  HIBERNATED: ['休眠', CirclePause],
  BLOCKED: ['阻塞', LockKeyhole],
  INTERRUPTED: ['中断', CircleAlert],
  PRUNED: ['已剪枝', OctagonX],
  VERIFIED: ['已验证', ShieldCheck],
  SOLVED: ['完成', CircleCheck],
  OPEN: ['待解决', CircleDashed],
  SATISFIED: ['已满足', CircleCheck],
  CLOSED: ['已关闭', OctagonX],
  CRITIC_APPROVED: ['评审通过', ShieldCheck],
  UNVERIFIED: ['未验证', CircleDashed],
  SANDBOX_PASSED: ['沙箱通过', ListChecks],
  INVALIDATED: ['已否决', OctagonX],
}
export function StatusBadge({ status }: { status: string }) {
  const [label, Icon] = states[status] ?? [status, CircleDashed]
  return (
    <span className="ar-status" data-status={status} title={status}>
      <Icon size={13} aria-hidden /> {label}
    </span>
  )
}

export type GraphItem = {
  id: string
  title: string
  status: string
  move?: string
  label?: string
  meta?: string
  depth?: number
}
type GraphNode = Node<GraphItem, 'item'>
type Link = { source: string; target: string; relation?: string }
type Props = { items: GraphItem[]; links: Link[]; onSelect: (id: string) => void }
const WIDTH = 244
const HEIGHT = 136

const Item = memo(function Item({ data, selected }: NodeProps<GraphNode>) {
  const Icon = data.move ? (moves[data.move]?.[1] ?? Waypoints) : Layers
  return (
    <div
      className="ar-node"
      data-status={data.status}
      data-move={data.move}
      data-selected={selected}
    >
      {data.status !== 'TOPIC' && <Handle type="target" position={Position.Top} />}
      <div className="ar-node-top">
        <code title={data.id}>{data.status === 'TOPIC' ? '研究课题' : data.id}</code>
        {data.depth && <small>第 {data.depth} 层</small>}
        {data.status !== 'TOPIC' && <StatusBadge status={data.status} />}
      </div>
      <strong title={data.title}>{data.title}</strong>
      <div className="ar-node-bottom">
        <Icon size={15} />
        <span>{data.move ? moveLabel(data.move) : data.label}</span>
        {data.meta ? <code title={data.meta}>{data.meta}</code> : <ArrowUpRight size={15} />}
      </div>
      <Handle type="source" position={Position.Bottom} />
    </div>
  )
})
const nodeTypes = { item: Item }

function layout(items: GraphItem[], links: Link[]) {
  const g = new dagre.graphlib.Graph()
  g.setGraph({ rankdir: 'TB', nodesep: 42, ranksep: 84, marginx: 32, marginy: 32 })
  g.setDefaultEdgeLabel(() => ({}))
  items.forEach(({ id }) => g.setNode(id, { width: WIDTH, height: HEIGHT }))
  links.forEach(({ source, target }) => g.setEdge(source, target))
  dagre.layout(g)
  const lookup = new Map(items.map((i) => [i.id, i]))
  const nodes: GraphNode[] = items.map((data) => {
    const { x, y } = g.node(data.id)
    return {
      id: data.id,
      type: 'item',
      data,
      position: { x: x - WIDTH / 2, y: y - HEIGHT / 2 },
      width: WIDTH,
      height: HEIGHT,
      ariaRole: 'button',
      ariaLabel: data.id + ' ' + data.title,
    }
  })
  const edges: Edge[] = links.map(({ source, target, relation }) => {
    const synthesis = lookup.get(target)?.move === 'SYNTHESIS'
    const active = lookup.get(target)?.status === 'ACTIVE'
    const color = synthesis ? '#8b5cf6' : active ? '#4f46e5' : '#9aa9c1'
    return {
      id: [source, target, relation].join(':'),
      source,
      target,
      animated: active,
      type: 'default',
      label: relation,
      labelStyle: { fontSize: 11, fill: '#52627b' },
      style: { stroke: color, strokeWidth: 1.7, strokeDasharray: synthesis ? '6 4' : undefined },
      markerEnd: { type: MarkerType.ArrowClosed, color, width: 15, height: 15 },
    }
  })
  return { nodes, edges }
}

const fit = { padding: 0.16, minZoom: 0.32, maxZoom: 1.08 }

function AutoFit({ topology }: { topology: string }) {
  const { fitView } = useReactFlow()
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      void fitView({ ...fit, duration: 220 })
    })
    return () => cancelAnimationFrame(frame)
  }, [fitView, topology])
  return null
}

export default function Graph({ items, links, onSelect }: Props) {
  const result = useMemo(() => layout(items, links), [items, links])
  const [nodes, setNodes, onNodesChange] = useNodesState(result.nodes)
  const topology = JSON.stringify([items.map((i) => i.id), links])
  useEffect(() => {
    // Preserve manual positioning on status-only updates.
    setNodes((previous) => {
      const byId = new Map(previous.map((node) => [node.id, node]))
      if (previous.length !== items.length || result.nodes.some((n) => !byId.has(n.id)))
        return result.nodes
      return result.nodes.map((node) => ({ ...byId.get(node.id)!, data: node.data }))
    })
  }, [items, result, setNodes])

  return (
    <div className="ar-flow">
      <ReactFlow<GraphNode>
        nodes={nodes}
        edges={result.edges}
        nodeTypes={nodeTypes}
        nodesConnectable={false}
        edgesFocusable={false}
        deleteKeyCode={null}
        onNodesChange={onNodesChange}
        onNodeClick={(_, node) => onSelect(node.id)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && event.target instanceof HTMLElement) {
            const id = event.target.closest<HTMLElement>('.react-flow__node')?.dataset.id
            if (id) onSelect(id)
          }
        }}
        minZoom={0.08}
        maxZoom={2.5}
        fitView
        fitViewOptions={fit}
      >
        <Background variant={BackgroundVariant.Dots} gap={22} size={1.4} color="#d6deeb" />
        <AutoFit topology={topology} />
        <Controls showInteractive={false} />
        {items.length > 8 && <MiniMap pannable zoomable nodeColor="#a5b4fc" nodeBorderRadius={7} />}
      </ReactFlow>
    </div>
  )
}
