-- AutoResearch V2 Schema (Single Source of Truth for user_version = 2)
-- All V1 tables in schema.sql remain intact for full backward compatibility.

-- 1. Responsibility Tree (Scopes)
CREATE TABLE IF NOT EXISTS scopes (
    scope_id TEXT PRIMARY KEY,
    parent_scope_id TEXT REFERENCES scopes(scope_id),
    root_branch_id TEXT,
    depth INTEGER NOT NULL DEFAULT 0,
    owner_epoch INTEGER NOT NULL DEFAULT 1,
    mandate_version INTEGER NOT NULL DEFAULT 1,
    mandate_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'PAUSED', 'SUSPENDED', 'CLOSED')),
    successor_scope_id TEXT,
    weight REAL NOT NULL DEFAULT 1.0,
    budget_limit_json TEXT NOT NULL DEFAULT '{}',
    budget_used_json TEXT NOT NULL DEFAULT '{}',
    reopen_when_json TEXT NOT NULL DEFAULT '[]',
    memory_summary TEXT NOT NULL DEFAULT '',
    memory_version INTEGER NOT NULL DEFAULT 0,
    memory_source_seq INTEGER NOT NULL DEFAULT 0,
    memory_omissions_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 2. Scope Handoff Audit Trail
CREATE TABLE IF NOT EXISTS scope_handoffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    from_epoch INTEGER NOT NULL,
    to_epoch INTEGER NOT NULL,
    from_owner TEXT NOT NULL DEFAULT '',
    to_owner TEXT NOT NULL,
    transferred_inbox_ids_json TEXT NOT NULL DEFAULT '[]',
    active_task_ids_json TEXT NOT NULL DEFAULT '[]',
    mandate_version INTEGER NOT NULL DEFAULT 1,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

-- 3. Logical Research Tasks
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    branch_id TEXT,
    owner_scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    requested_by TEXT NOT NULL DEFAULT 'S-GLOBAL',
    task_kind TEXT NOT NULL DEFAULT 'EXPLORE',
    task_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'READY' CHECK (status IN (
        'READY', 'LEASED', 'RUNNING', 'WAITING', 'REPORTED',
        'CLOSED', 'UNCERTAIN', 'CANCEL_REQUESTED', 'CANCELLED'
    )),
    experiment_id TEXT,
    replicate_id TEXT NOT NULL DEFAULT 'rep-1',
    purpose TEXT NOT NULL DEFAULT 'explore',
    question TEXT NOT NULL DEFAULT '',
    expected_evidence_json TEXT NOT NULL DEFAULT '[]',
    decision_triggers_json TEXT NOT NULL DEFAULT '[]',
    reopen_when_json TEXT NOT NULL DEFAULT '[]',
    decision_record_json TEXT,
    task_namespace TEXT NOT NULL DEFAULT 'main',
    priority REAL NOT NULL DEFAULT 0.5,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_scope_status ON tasks(owner_scope_id, status);
CREATE INDEX IF NOT EXISTS idx_tasks_branch ON tasks(branch_id);

-- 4. Task Execution Attempts (append-only history per dispatch)
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    experiment_id TEXT NOT NULL,
    replicate_id TEXT NOT NULL DEFAULT 'rep-1',
    purpose TEXT NOT NULL DEFAULT 'explore',
    lease_epoch INTEGER NOT NULL DEFAULT 1,
    run_epoch INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'LEASED' CHECK (status IN (
        'LEASED', 'RUNNING', 'REPORTED', 'UNCERTAIN', 'CANCEL_REQUESTED', 'CANCELLED', 'FAILED'
    )),
    input_snapshot_hash TEXT NOT NULL DEFAULT '',
    policy_version INTEGER NOT NULL DEFAULT 1,
    author_call_id INTEGER,
    author_backend TEXT,
    author_model TEXT,
    author_effort TEXT,
    extractor_backend TEXT,
    extractor_model TEXT,
    request_id TEXT,
    provider_request_id TEXT,
    lease_expires_at TEXT,
    error_kind TEXT,
    error_category TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_attempts_task ON attempts(task_id, lease_epoch);

-- 5. Idempotent Author Submissions (early / final / correction)
CREATE TABLE IF NOT EXISTS submissions (
    receipt_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL,
    submission_id TEXT NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('early', 'final', 'correction')),
    content_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    conflict_flag INTEGER NOT NULL DEFAULT 0,
    conflict_payload_json TEXT,
    is_late INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(attempt_id, submission_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uniq_attempt_final_submission
    ON submissions(attempt_id) WHERE stage = 'final' AND conflict_flag = 0;

-- 6. Versioned Findings with T0-T4 & guard_applied_at Telemetry
CREATE TABLE IF NOT EXISTS findings (
    finding_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    attempt_id TEXT NOT NULL,
    task_id TEXT,
    scope_id TEXT,
    task_outcome TEXT NOT NULL,
    question TEXT NOT NULL DEFAULT '',
    observed_json TEXT NOT NULL DEFAULT '[]',
    interpretation TEXT NOT NULL DEFAULT '',
    scope_conditions_json TEXT NOT NULL DEFAULT '[]',
    artifacts_json TEXT NOT NULL DEFAULT '[]',
    candidate_claims_json TEXT NOT NULL DEFAULT '[]',
    unresolved_json TEXT NOT NULL DEFAULT '[]',
    reopen_when_json TEXT NOT NULL DEFAULT '[]',
    suggested_action TEXT NOT NULL DEFAULT '',
    t0_ready_at TEXT,
    t1_recorded_at TEXT NOT NULL,
    t2_visible_at TEXT,
    t3_handled_at TEXT,
    t4_effective_at TEXT,
    guard_applied_at TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(finding_id, revision)
);

-- 7. Structured Failure Memory
CREATE TABLE IF NOT EXISTS failure_records (
    id TEXT PRIMARY KEY,
    task_id TEXT,
    attempt_id TEXT,
    scope_id TEXT,
    category TEXT NOT NULL CHECK (category IN (
        'counterexample', 'inconclusive', 'engineering_failed',
        'format_error', 'control_error', 'uncertain'
    )),
    problem_norm TEXT NOT NULL DEFAULT '',
    premises_json TEXT NOT NULL DEFAULT '[]',
    env_fingerprint TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT '',
    stop_condition TEXT NOT NULL DEFAULT '',
    witness_json TEXT NOT NULL DEFAULT '{}',
    reopen_when_json TEXT NOT NULL DEFAULT '[]',
    superseded_by TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_failures_norm ON failure_records(problem_norm);

-- 8. Persistent Scope Inbox
CREATE TABLE IF NOT EXISTS inbox_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    event_id INTEGER NOT NULL,
    causation_id INTEGER,
    kind TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'NORMAL' CHECK (priority IN ('CRITICAL', 'HIGH', 'NORMAL', 'LOW')),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'READ', 'HANDLED')),
    owner_epoch_read INTEGER,
    owner_epoch_handled INTEGER,
    handled_decision_id TEXT,
    handled_reason TEXT,
    t0_ready_at TEXT,
    t1_recorded_at TEXT NOT NULL,
    t2_visible_at TEXT,
    t3_handled_at TEXT,
    t4_effective_at TEXT,
    guard_applied_at TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(scope_id, event_id)
);
CREATE INDEX IF NOT EXISTS idx_inbox_scope_status ON inbox_items(scope_id, status, priority, id);

-- 9. Committed / Rejected Scope Decisions
CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    owner_epoch INTEGER NOT NULL,
    run_epoch INTEGER NOT NULL DEFAULT 0,
    policy_version INTEGER NOT NULL DEFAULT 1,
    basis_versions_json TEXT NOT NULL DEFAULT '{}',
    read_event_ids_json TEXT NOT NULL DEFAULT '[]',
    action_key TEXT UNIQUE NOT NULL,
    decision_kind TEXT NOT NULL,
    decision_record_json TEXT,
    status TEXT NOT NULL CHECK (status IN ('COMMITTED', 'REJECTED_STALE', 'REJECTED_GUARD', 'DUPLICATE')),
    rejection_diff_json TEXT,
    created_at TEXT NOT NULL
);

-- 10. Execution Dependencies (ALL / ANY / OPTIONAL)
CREATE TABLE IF NOT EXISTS execution_dependencies (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    scope_id TEXT NOT NULL REFERENCES scopes(scope_id),
    dep_group_id TEXT NOT NULL DEFAULT 'default',
    mode TEXT NOT NULL CHECK (mode IN ('ALL', 'ANY', 'OPTIONAL')),
    is_mandatory_guard INTEGER NOT NULL DEFAULT 0,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    expected_scope_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'WAITING' CHECK (status IN ('WAITING', 'SATISFIED', 'FAILED', 'UNSATISFIABLE')),
    satisfied_by_ref TEXT,
    deadline_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exec_deps_task ON execution_dependencies(task_id, status);
CREATE INDEX IF NOT EXISTS idx_exec_deps_target ON execution_dependencies(target_kind, target_id, status);

-- 11. Versioned Claim Revisions
CREATE TABLE IF NOT EXISTS claim_revisions (
    claim_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    card_id TEXT,
    claim_type TEXT NOT NULL DEFAULT 'analytic_formal',
    statement TEXT NOT NULL,
    scope_conditions_json TEXT NOT NULL DEFAULT '[]',
    evidence_bundle_json TEXT NOT NULL DEFAULT '{}',
    verification_rule_version TEXT NOT NULL DEFAULT 'v2',
    validity_status TEXT NOT NULL DEFAULT 'UNVERIFIED' CHECK (validity_status IN (
        'UNVERIFIED', 'VALID', 'CONTESTED', 'NARROWED', 'RETRACTED'
    )),
    validity_epoch INTEGER NOT NULL DEFAULT 1,
    superseded_by_revision INTEGER,
    task_namespace TEXT NOT NULL DEFAULT 'main',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(claim_id, revision)
);

-- 12. Conjunctive Support Paths (multiple rows per claim form OR; premises inside row form AND)
CREATE TABLE IF NOT EXISTS claim_supports (
    support_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL,
    claim_revision INTEGER NOT NULL,
    premise_refs_json TEXT NOT NULL DEFAULT '[]',
    source_group_id TEXT NOT NULL DEFAULT 'default',
    shared_calibration_refs_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'PENDING_RECHECK', 'INVALIDATED')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(claim_id, claim_revision) REFERENCES claim_revisions(claim_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_supports_claim ON claim_supports(claim_id, claim_revision, status);

-- 13. Independent Claim Challenges
CREATE TABLE IF NOT EXISTS claim_challenges (
    challenge_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL,
    claim_revision INTEGER NOT NULL,
    challenger_ref TEXT NOT NULL DEFAULT '',
    quantifier_target TEXT NOT NULL DEFAULT '',
    witness_json TEXT NOT NULL DEFAULT '{}',
    severity TEXT NOT NULL DEFAULT 'CRITICAL' CHECK (severity IN ('CRITICAL', 'ADVISORY')),
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN (
        'OPEN', 'RESOLVED_DISMISSED', 'RESOLVED_NARROWED', 'RESOLVED_RETRACTED'
    )),
    resolved_by_verdict_id TEXT,
    guard_applied_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(claim_id, claim_revision) REFERENCES claim_revisions(claim_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_challenges_claim ON claim_challenges(claim_id, claim_revision, status);

-- 14. Context Citations (provenance for session taint/revocation on retraction)
CREATE TABLE IF NOT EXISTS context_citations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    context_id TEXT NOT NULL,
    session_id TEXT,
    branch_id TEXT,
    scope_id TEXT,
    evidence_ref TEXT NOT NULL,
    evidence_revision INTEGER,
    use_kind TEXT NOT NULL CHECK (use_kind IN ('PROVIDED', 'USED_AS_BASIS', 'HISTORICAL_CHALLENGE')),
    tainted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ctx_citations_ref ON context_citations(evidence_ref, use_kind);
CREATE INDEX IF NOT EXISTS idx_ctx_citations_branch ON context_citations(branch_id, tainted);

-- 15. Background Search Jobs & Independent Subscribers
CREATE TABLE IF NOT EXISTS search_jobs (
    job_id TEXT PRIMARY KEY,
    cache_key TEXT NOT NULL,
    query TEXT NOT NULL,
    spec_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
        'PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED', 'UNAVAILABLE'
    )),
    sources_json TEXT NOT NULL DEFAULT '[]',
    findings_json TEXT NOT NULL DEFAULT '[]',
    error_message TEXT,
    cost_json TEXT NOT NULL DEFAULT '{}',
    index_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_search_cache ON search_jobs(cache_key, status);

CREATE TABLE IF NOT EXISTS search_subscribers (
    job_id TEXT NOT NULL REFERENCES search_jobs(job_id),
    scope_id TEXT NOT NULL,
    task_id TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'CANCELLED')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(job_id, scope_id)
);

-- 16. Cross-Direction Problem Matching (advisory only, never hard waits)
CREATE TABLE IF NOT EXISTS cross_direction_matches (
    match_id TEXT PRIMARY KEY,
    source_event_id INTEGER NOT NULL,
    source_scope_id TEXT NOT NULL,
    target_scope_id TEXT NOT NULL,
    target_problem_version INTEGER NOT NULL DEFAULT 1,
    source_evidence_ref TEXT NOT NULL,
    trigger_kind TEXT NOT NULL,
    why_relevant TEXT NOT NULL,
    mismatched_conditions_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'SUGGESTED' CHECK (status IN (
        'SUGGESTED', 'IGNORED', 'FOLLOWED_UP', 'BOUND_DEP', 'REJECTED'
    )),
    disposition_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source_evidence_ref, target_scope_id, target_problem_version)
);

-- 17. Deduplicated Verification Jobs
CREATE TABLE IF NOT EXISTS verification_jobs (
    job_id TEXT PRIMARY KEY,
    action_key TEXT UNIQUE NOT NULL,
    finding_id TEXT NOT NULL,
    finding_revision INTEGER NOT NULL DEFAULT 1,
    rule_version TEXT NOT NULL DEFAULT 'v2',
    evidence_bundle_hash TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT 'verify_finding',
    replicate_id TEXT NOT NULL DEFAULT 'rep-1',
    card_id TEXT,
    challenge_id TEXT,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')),
    verdict_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 18. Shared Evaluation Access History (tree-wide contamination tracking)
CREATE TABLE IF NOT EXISTS eval_datasets (
    dataset_id TEXT PRIMARY KEY,
    source_fingerprint TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('EXPLORATION', 'VALIDATION', 'BLIND_FINAL')),
    sampling_unit TEXT NOT NULL DEFAULT 'sample',
    calibration_ref TEXT NOT NULL DEFAULT '',
    split_version TEXT NOT NULL DEFAULT 'v1',
    isolation_verified INTEGER NOT NULL DEFAULT 1,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_eval_fingerprint ON eval_datasets(source_fingerprint);

CREATE TABLE IF NOT EXISTS eval_access_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id TEXT NOT NULL REFERENCES eval_datasets(dataset_id),
    source_fingerprint TEXT NOT NULL,
    branch_id TEXT,
    scope_id TEXT,
    task_id TEXT,
    attempt_id TEXT,
    access_kind TEXT NOT NULL CHECK (access_kind IN ('READ', 'FEEDBACK', 'BLIND_VERDICT')),
    candidate_ref TEXT NOT NULL DEFAULT '',
    feedback_summary TEXT NOT NULL DEFAULT '',
    contaminated_by_json TEXT NOT NULL DEFAULT '[]',
    independence_verified INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_eval_access_fp ON eval_access_log(source_fingerprint);

-- 19. Structured Acceptance Criteria (immutable original text)
CREATE TABLE IF NOT EXISTS acceptance_items (
    item_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1,
    original_text TEXT NOT NULL,
    required_evidence_types_json TEXT NOT NULL DEFAULT '[]',
    exclusions_json TEXT NOT NULL DEFAULT '[]',
    rule TEXT NOT NULL DEFAULT 'requires_valid_bound_claim',
    scope_conditions_json TEXT NOT NULL DEFAULT '[]',
    accepts_refutation INTEGER NOT NULL DEFAULT 0,
    requires_human_confirm INTEGER NOT NULL DEFAULT 0,
    human_confirmed INTEGER NOT NULL DEFAULT 0,
    bound_claim_refs_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'UNEVALUATED' CHECK (status IN (
        'SATISFIED', 'CONDITIONAL', 'REFUTED', 'INSUFFICIENT_EVIDENCE', 'UNEVALUATED'
    )),
    task_namespace TEXT NOT NULL DEFAULT 'main',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 20. Project-Level Budget Reservations
CREATE TABLE IF NOT EXISTS budget_reservations (
    ticket_id TEXT PRIMARY KEY,
    operation_id TEXT UNIQUE NOT NULL,
    scope_id TEXT,
    pool_id TEXT NOT NULL,
    unit TEXT NOT NULL,
    reserved_amount REAL NOT NULL,
    settled_amount REAL,
    state TEXT NOT NULL CHECK (state IN ('RESERVED', 'SETTLED', 'UNCERTAIN', 'RELEASED')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_budget_res_state ON budget_reservations(state, unit);
