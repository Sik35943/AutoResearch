import { useMemo } from 'react'
import type { Tree } from '../types'
import Graph from './Graph'

export default function ExplorationTreeView({
  tree,
  onSelect,
}: {
  tree: Tree
  onSelect: (id: string) => void
}) {
  const items = useMemo(
    () =>
      tree.nodes.map((node) => ({
        id: node.id,
        title: node.title,
        move: node.epistemic_move,
        status: node.status,
        meta: node.blocked_by_want_id || node.niche_tag,
      })),
    [tree.nodes],
  )

  return <Graph items={items} links={tree.edges} onSelect={onSelect} />
}
