export interface Doctor {
  os: string
  cpu: string
  cpu_count: number
  gpu: string
  backends: Record<
    string,
    { available: boolean; detail?: string; version?: string; reason?: string }
  >
  tools: Record<string, string | boolean | null>
}
export const standardEfforts = ['low', 'medium', 'high', 'xhigh'] as const
export const codexEfforts = [...standardEfforts, 'max', 'ultra', 'persistent'] as const
export type ReasoningEffort = (typeof codexEfforts)[number]
export interface ModelPin {
  backend: 'codex_cli' | 'agy_cli' | 'http_api'
  model: string
  reasoning_effort: ReasoningEffort | null
}
export interface Limits {
  branch_timeout_seconds: number
  cli_timeout_mode?: 'unlimited' | 'total' | 'idle'
  max_iterations: number | null
  max_wall_hours: number | null
  codex_reserve_percent: number
  agy_reserve_percent: number
}
export interface RunState {
  limits?: Limits
  pause_reason?: string | null
  next_action?: { role: string; branch_id: string | null } | null
  branch_actions?: { role: string; branch_id: string }[]
  quota_remaining?: number | null
  quota_backend?: string | null
  status:
    | 'IDLE'
    | 'RUNNING'
    | 'INITIALIZING'
    | 'PAUSING'
    | 'PAUSED'
    | 'PAUSED_ON_ERROR'
    | 'COMPLETED'
  iteration: number
  started_at: string | null
  updated_at: string
  last_error_code: string | null
  last_error_message: string | null
  last_error_backend: string | null
  last_error_model: string | null
  active_branch_ids: string[]
  stagnation_counter: number
  elapsed_seconds?: number
}
export interface TokenUsage {
  calls: number
  reported: number
  total: number
}
export interface Project {
  usage?: TokenUsage
  project_id: string
  name: string
  path: string
  created_at: string
  model_policy: {
    default: ModelPin
    strict_pin: true
    halt_on_error: true
    role_overrides: Record<string, ModelPin | null>
    branch_overrides?: Record<string, Record<string, ModelPin>>
  }
  execution: Limits & {
    enabled_tools: Record<string, boolean | string>
  }
  problem: {
    title: string
    statement: string
    success_criteria: string[]
    initial_axioms: string[]
    known_barriers: string[]
  }
  run_state: RunState
  counts: { branches: number; cards: number; references: number }
}
export interface Branch {
  id: string
  parent_id: string | null
  merged_from: string[]
  title: string
  epistemic_move: string
  niche_tag: string
  hypothesis: string
  status: string
  priority_score: number
  ucb_visits: number
  ucb_value: number
  blocked_by_want_id: string | null
  workspace_uri: string
  provenance_backend: string | null
  provenance_model: string | null
  summary: string | null
  created_at: string
  updated_at: string
}
export interface Tree {
  nodes: Branch[]
  edges: { source: string; target: string }[]
  run_state: RunState
}
export interface BlobInfo {
  sha256: string
  filename: string
  mime_type: string
  byte_size: number
  blob_uri: string
  source_branch_id: string | null
  caption: string | null
  created_at: string
}
export interface ResearchEvent {
  seq: number
  timestamp: string
  event_type: string
  branch_id: string | null
  actor_role: string | null
  payload: Record<string, unknown>
}
export interface NodeDetail {
  reports?: { timestamp: string; role: string; uri: string; content: string }[]
  branch: Branch
  notes: string
  brief: string
  scripts: { name: string; uri: string; content: string }[]
  logs: ResearchEvent[]
  blobs: BlobInfo[]
}
export interface Card {
  id: string
  tier: 'L1' | 'L2' | 'L_NEG'
  card_type: string
  title: string
  statement: string
  assumptions: string[]
  scope_boundary: string
  source_branch_id: string | null
  file_uri: string
  verification_status: string
  verification_evidence: Record<string, unknown>
  repro_script_uri: string | null
  artifact_blob_uris: string[]
  provenance_backend: string
  provenance_model: string
  created_at: string
  updated_at: string
}
export interface Want {
  id: string
  requester_branch_id: string
  title: string
  formal_gap: string
  known_context: string
  keywords: string[]
  status: string
  satisfied_by_card_id: string | null
  file_uri: string
  created_at: string
  updated_at: string
}
export interface Dependency {
  card_id: string
  depends_on_id: string
  relation: string
}
export interface Board {
  cards: Card[]
  dependencies: Dependency[]
  wants: Want[]
}
