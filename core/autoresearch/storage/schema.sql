
-- Project runtime metadata & checkpoint state
CREATE TABLE IF NOT EXISTS run_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    status TEXT NOT NULL CHECK (status IN (
        'IDLE', 'INITIALIZING', 'RUNNING', 'PAUSING',
        'PAUSED', 'PAUSED_ON_ERROR', 'COMPLETED'
    )),
    iteration INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    updated_at TEXT NOT NULL,
    last_error_code TEXT,
    last_error_message TEXT,
    last_error_backend TEXT,
    last_error_model TEXT,
    active_branch_ids_json TEXT NOT NULL DEFAULT '[]',
    stagnation_counter INTEGER NOT NULL DEFAULT 0
);

-- Exploration Tree (Process Layer)
CREATE TABLE IF NOT EXISTS branches (
    id TEXT PRIMARY KEY,                         -- e.g. "B-001", "B-001.1", "B-001.1.2"
    parent_id TEXT REFERENCES branches(id),
    merged_from_json TEXT NOT NULL DEFAULT '[]', -- Parent IDs if created by Cross-Branch Synthesizer
    title TEXT NOT NULL,
    epistemic_move TEXT NOT NULL CHECK (epistemic_move IN (
        'AXIOM_INIT', 'REFORMULATION', 'TOY_PROBE',
        'OBSTRUCTION_BREAK', 'DEEP_DERIVATION', 'SYNTHESIS'
    )),
    niche_tag TEXT NOT NULL,                     -- MAP-Elites diversity niche (dynamically assigned)
    hypothesis TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'PENDING', 'ACTIVE', 'BLOCKED', 'HIBERNATED',
        'INTERRUPTED', 'PRUNED', 'VERIFIED', 'SOLVED'
    )),
    priority_score REAL NOT NULL DEFAULT 0.5,
    ucb_visits INTEGER NOT NULL DEFAULT 0,
    ucb_value REAL NOT NULL DEFAULT 0.0,
    blocked_by_want_id TEXT,
    workspace_uri TEXT NOT NULL,                 -- capsule://branches/<id>
    provenance_backend TEXT,
    provenance_model TEXT,
    summary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Shared Blackboard Cards (Epistemic DAG Layer: L1, L2, L-Neg)
CREATE TABLE IF NOT EXISTS blackboard_cards (
    id TEXT PRIMARY KEY,                         -- e.g. "L2-001", "NEG-004", "L1-002"
    tier TEXT NOT NULL CHECK (tier IN ('L1', 'L2', 'L_NEG')),
    card_type TEXT NOT NULL,                     -- lemma | theorem | scaling_law | counterexample | obstruction | tool_code
    title TEXT NOT NULL,
    statement TEXT NOT NULL,                     -- Core mathematical/physical statement (LaTeX allowed)
    assumptions_json TEXT NOT NULL DEFAULT '[]', -- Explicit preconditions required for validity
    scope_boundary TEXT NOT NULL DEFAULT '',
    source_branch_id TEXT REFERENCES branches(id),
    file_uri TEXT NOT NULL,                      -- capsule://blackboard/L2/L2-001.md
    verification_status TEXT NOT NULL CHECK (verification_status IN (
        'UNVERIFIED', 'SANDBOX_PASSED', 'CRITIC_APPROVED', 'INVALIDATED'
    )),
    verification_evidence_json TEXT NOT NULL DEFAULT '{}',
    repro_script_uri TEXT,                       -- capsule://...
    artifact_blob_uris_json TEXT NOT NULL DEFAULT '[]',
    provenance_backend TEXT NOT NULL,
    provenance_model TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Logical Dependencies between Blackboard Cards (DAG Edges)
CREATE TABLE IF NOT EXISTS card_dependencies (
    card_id TEXT NOT NULL REFERENCES blackboard_cards(id) ON DELETE CASCADE,
    depends_on_id TEXT NOT NULL REFERENCES blackboard_cards(id) ON DELETE CASCADE,
    relation TEXT NOT NULL CHECK (relation IN ('USES', 'EXTENDS', 'REFUTES', 'SALVAGED_FROM')),
    PRIMARY KEY (card_id, depends_on_id, relation)
);

-- Want-List (Cross-Branch Asynchronous Subgoal Bounties)
CREATE TABLE IF NOT EXISTS want_items (
    id TEXT PRIMARY KEY,                         -- e.g. "WANT-001"
    requester_branch_id TEXT NOT NULL REFERENCES branches(id),
    title TEXT NOT NULL,
    formal_gap TEXT NOT NULL,                    -- Exact mathematical/physical missing piece
    known_context TEXT NOT NULL,
    keywords_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'SATISFIED', 'CLOSED')),
    satisfied_by_card_id TEXT REFERENCES blackboard_cards(id),
    file_uri TEXT NOT NULL,                      -- capsule://blackboard/want_list/WANT-001.md
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Append-Only Event Sourcing Log (Crash Recovery + Live UI Stream)
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,                    -- BRANCH_CREATED, STEP_STARTED, SANDBOX_RUN, CRITIC_VERDICT, CARD_PROMOTED, WANT_MATCHED, BRANCH_WOKEN, RUN_HALTED_ON_ERROR, etc.
    branch_id TEXT,
    actor_role TEXT,
    payload_json TEXT NOT NULL
);

-- Content-Addressed Blobs Metadata (Plots, Matrices, Counterexamples)
CREATE TABLE IF NOT EXISTS blobs (
    sha256 TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    blob_uri TEXT NOT NULL,                      -- capsule://blobs/<sha256><ext>
    source_branch_id TEXT REFERENCES branches(id),
    caption TEXT,
    created_at TEXT NOT NULL
);

-- Local References Full-Text Index (Zero External Vector DB)
CREATE TABLE IF NOT EXISTS ref_documents (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    file_uri TEXT NOT NULL,                      -- capsule://references/<filename>
    sha256 TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 0,
    indexed_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS ref_chunks_fts USING fts5(
    doc_id UNINDEXED,
    filename,
    section_label,
    content
);

-- Blackboard Full-Text Search (for fast relevant card pull without context flooding)
CREATE VIRTUAL TABLE IF NOT EXISTS blackboard_fts USING fts5(
    card_id UNINDEXED,
    tier UNINDEXED,
    title,
    statement,
    assumptions
);

-- Idempotent projections of committed state, replayed on open.
CREATE TABLE IF NOT EXISTS pending_files (uri TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS checkpoints (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS branch_cards (
    branch_id TEXT NOT NULL REFERENCES branches(id),
    card_id TEXT NOT NULL REFERENCES blackboard_cards(id),
    PRIMARY KEY(branch_id, card_id)
);
CREATE INDEX IF NOT EXISTS branch_state ON branches(status);
CREATE INDEX IF NOT EXISTS branch_events ON events(branch_id, seq);
CREATE TRIGGER IF NOT EXISTS immutable_events_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_events_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
