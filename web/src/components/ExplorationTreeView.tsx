import { useMemo, useState } from 'react'
import { GitFork, Layers, Network } from 'lucide-react'
import type { Tree } from '../types'
import Graph, { type GraphItem } from './Graph'

const root = '@topic'

export default function ExplorationTreeView({
  tree,
  title,
  onSelect,
}: {
  tree: Tree
  title: string
  onSelect: (id: string) => void
}) {
  const [focus, setFocus] = useState('')
  const [details, setDetails] = useState(false)
  const { items, links, roots, depth } = useMemo(() => {
    const incoming = new Set(tree.edges.map((e) => e.target))
    const roots = tree.nodes.filter((n) => !incoming.has(n.id))
    const all = [...roots.map((n) => ({ source: root, target: n.id })), ...tree.edges]
    const children = new Map<string, string[]>()
    const parents = new Map<string, number>()
    for (const { source, target } of all) {
      if (!children.has(source)) children.set(source, [])
      children.get(source)!.push(target)
      parents.set(target, (parents.get(target) || 0) + 1)
    }
    // Longest path across the DAG, including multi-parent synthesis branches.
    const level = new Map([[root, 0]])
    const queue = [root]
    const visible = new Set([root])
    for (const id of queue) {
      for (const child of children.get(id) ?? []) {
        level.set(child, Math.max(level.get(child) ?? 0, (level.get(id) ?? 0) + 1))
        if (!focus || child === focus || (id !== root && visible.has(id))) visible.add(child)
        const left = parents.get(child)! - 1
        parents.set(child, left)
        if (!left) queue.push(child)
      }
    }
    const links = all.filter((e) => visible.has(e.source) && visible.has(e.target))
    const items: GraphItem[] = [
      { id: root, title, status: 'TOPIC', label: '探索起点' },
    ]
    let depth = 0
    for (const node of tree.nodes) {
      if (!visible.has(node.id)) continue
      const d = level.get(node.id) ?? 1
      depth = Math.max(depth, d)
      items.push({
        id: node.id,
        title: node.title,
        move: node.epistemic_move,
        status: node.status,
        depth: d,
        meta: node.blocked_by_want_id || node.niche_tag,
      })
    }
    return { items, links, roots, depth }
  }, [tree, title, focus])
  return (
    <div className="tree-work">
      <div className="tree-summary">
        <GitFork size={15} />
        {roots.length} 个主方向
        <Layers size={15} />
        最深 {depth} 层
        <span>
          <Network size={14} /> {tree.run_state.active_branch_ids.length} 个分支执行中
        </span>
        <select aria-label="聚焦主分支" value={focus} onChange={(e) => setFocus(e.target.value)}>
          <option value="">完整探索树</option>
          {roots.map((node) => (
            <option key={node.id} value={node.id}>
              {node.id} · {node.title}
            </option>
          ))}
        </select>
      </div>
      {details && (
        <div className="tree-info">
          <b>{title}</b> · 共 {tree.nodes.length} 个分支，
          {tree.nodes.filter((n) => n.status === 'PENDING').length}{' '}
          个待执行。点击分支查看假设、报告和验证结果。
        </div>
      )}
      <Graph
        items={items}
        links={links}
        onSelect={(id) => (id === root ? setDetails((x) => !x) : onSelect(id))}
      />
    </div>
  )
}
