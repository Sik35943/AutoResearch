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
    architecture?: ArchitectureConfig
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
export type OrchestrationMode = 'v1_legacy' | 'v2_planner' | 'v2_hierarchical'
export interface ArchitectureConfig {
  mode: OrchestrationMode
  direct_handoff: boolean
  async_literature: boolean
  async_harvest: boolean
  strict_guards: boolean
  directed_context: boolean
  cross_direction_matching: boolean
  max_scope_depth: number
  machine_hard_cap: boolean
  independent_eval_tracking: boolean
  structured_acceptance: boolean
}
export interface V2AcceptanceItem {
  item_id: string
  original_text: string
  task_namespace: string
  status: string
  bound_claim_refs: string[]
  accepts_refutation: boolean
  requires_human_confirm: boolean
  reasons: string[]
}
export interface FourAxisStatus {
  scientific_status: string
  execution_status: string
  accounting_status: string
  deliverable_status: string
  accounting_boundary: 'project_only' | 'machine_hard_cap'
  items: V2AcceptanceItem[]
  open_challenges: number
  uncertain_tickets: number
  blockers: string[]
}
export interface V2LatencyBucket {
  count: number
  p50_ms: number | null
  p95_ms: number | null
}
export interface V2Latency {
  total_inbox_items: number
  pending_count: number
  t0_missing_count: number
  t0_missing_rate: number
  t0_to_t1: V2LatencyBucket
  t1_to_t2: V2LatencyBucket
  t2_to_t3: V2LatencyBucket
  t3_to_t4: V2LatencyBucket
  t1_to_guard: V2LatencyBucket
}
export interface V2Overview {
  project_id: string
  schema_version: number
  architecture: ArchitectureConfig
  four_axis: FourAxisStatus
  accounting_boundary: {
    boundary: 'project_only' | 'machine_hard_cap'
    cross_project_enforcement: boolean
    note: string
  }
  latency: V2Latency
  counts: Record<string, number>
}
export interface V2Scope {
  scope_id: string
  parent_scope_id: string | null
  root_branch_id: string | null
  depth: number
  owner_epoch: number
  mandate_version: number
  mandate: Record<string, unknown>
  status: string
  successor_scope_id: string | null
  weight: number
  unread_inbox: number
  pending_inbox: number
  tasks: {
    task_id: string
    branch_id: string | null
    task_kind: string
    status: string
    priority: number
    question: string
  }[]
  waiting_dependencies: {
    id: string
    task_id: string
    mode: string
    target_kind: string
    target_id: string
    status: string
  }[]
}
export interface V2InboxItem {
  id: number
  scope_id: string
  event_id: number
  kind: string
  priority: string
  status: string
  owner_epoch_read: number | null
  owner_epoch_handled: number | null
  handled_reason: string | null
  t0_ready_at: string | null
  t1_recorded_at: string
  t2_visible_at: string | null
  t3_handled_at: string | null
  t4_effective_at: string | null
  guard_applied_at: string | null
  payload: Record<string, unknown>
}
export interface V2Claim {
  claim_id: string
  revision: number
  card_id: string | null
  claim_type: string
  statement: string
  scope_conditions: string[]
  verification_rule_version: string
  validity_status: string
  validity_epoch: number
  superseded_by_revision: number | null
  task_namespace: string
}
export interface V2Support {
  support_id: string
  claim_id: string
  claim_revision: number
  premise_refs: string[]
  source_group_id: string
  shared_calibration_refs: string[]
  status: string
}
export interface V2Challenge {
  challenge_id: string
  claim_id: string
  claim_revision: number
  challenger_ref: string
  quantifier_target: string
  severity: string
  status: string
  guard_applied_at: string | null
}
export interface V2SearchJob {
  job_id: string
  query: string
  status: string
  sources: unknown[]
  error_message: string | null
  subscribers: { scope_id: string; task_id: string | null; status: string }[]
}
export interface V2EvalAccess {
  id: number
  dataset_id: string
  source_fingerprint: string
  branch_id: string | null
  access_kind: string
  independence_verified: number | boolean
  contaminated_by: unknown[]
  created_at: string
}
export interface V2Decision {
  decision_id: string
  scope_id: string
  owner_epoch: number
  decision_kind: string
  status: string
  action_key: string
  rejection_diff: Record<string, unknown> | null
  created_at: string
}
export interface Board {
  cards: Card[]
  dependencies: Dependency[]
  wants: Want[]
}
