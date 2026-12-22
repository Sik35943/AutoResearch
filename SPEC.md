# AutoResearch — Engineering Specification (v1.0)

> **Target Executor**: Autonomous Coding Agent (e.g., GPT-6.3-Astral)
> **Workspace Root**: `d:\AutoResearch`
> **Design Philosophy**: **Thin Agentic Harness ("The Bitter Lesson")** — Keep the orchestration layer thin, deterministic, and domain-agnostic. Give frontier reasoning models maximum cognitive freedom (how to decompose from first principles, how to branch, when to spawn a subagent to write LaTeX papers), while strictly enforcing the system-engineering guarantees models cannot reliably enforce alone: **project isolation, persistent resumable state, shared blackboard DAG with wake-up, hard verification + independent adversarial critic, strict model pinning with fail-fast checkpointing, and visual workbench UI**.

---

## 1. Product Vision & Non-Negotiable Invariants

AutoResearch is an open-source, cross-platform, unattended autonomous research software framework built for **0→1 foundational discovery** (pure mathematics, theoretical physics / PDEs, foundational algorithms & ML theory, inverse problems, etc.).

### 1.1 Core Invariants (MUST NEVER BE VIOLATED)

1. **Domain-Agnostic 0→1 Kernel (No Hardcoded Discipline Pipelines)**
   - NEVER hardcode discipline-specific branch templates (e.g., do NOT hardcode "regularization / algorithm / physics" branches).
   - Exploration branches emerge dynamically via general epistemic moves: *Representation Reformulation*, *Toy-Model Reduction & High-Precision Probing*, *Obstruction / Barrier Analysis*, *Cross-Branch Synthesis*, and *Post-Mortem Byproduct Harvesting*.
   - Literature search is treated as a **"Known Territory & Barriers Map"**, NOT a paper-cloning template.

2. **Thin Harness — Do NOT Over-Engineer Model-Native Tasks**
   - Do NOT build rigid deterministic LaTeX templating/typesetting engines. When the user (or the Director) wants a LaTeX manuscript/proof report, spawn a normal **Manuscript Subagent** with read access to the Blackboard DAG (`blackboard/`), generated figures (`blobs/`), and an optional LaTeX compile command (`tectonic`/`xelatex`/`pdflatex` if available) so the model writes, compiles, and fixes the `.tex` autonomously.

3. **Strict Model Pinning & Fail-Fast Atomic Halt (Zero Silent Fallback)**
   - Every project MUST pin an exact `(backend, model, reasoning_effort)` tuple. A branch-specific role pin takes precedence over a project role pin, then the project default. Child branches resolve their own pins independently.
   - **FORBIDDEN**: Never automatically fall back, downgrade, or switch models when rate-limited, quota-exhausted, or encountering an error. An explicit user change through the project model-policy endpoint updates the manifest and checkpoint together and records the change in the event log. Running calls retain their original pins unless the user explicitly interrupts and resumes the project.
   - **Required Behavior on Error / Rate Limit / Quota Exhaustion**:
     1. Discard or mark the in-flight uncommitted step as `INTERRUPTED` (**NEVER write partial or unverified output to the Blackboard**).
     2. Atomically record a `RUN_HALTED_ON_ERROR` event with exact error details, exit code, stderr excerpt, and pinned model ID into `state.sqlite`.
     3. Transition project run status to `PAUSED_ON_ERROR` and exit cleanly.
     4. Wait for explicit user action (`Resume`) to continue with the exact same pinned model from the last committed checkpoint.

4. **Physical Project Isolation & Zero-Dependency Cross-Machine Portability**
   - The installed software runtime (`AutoResearch`) is **stateless** with respect to research data.
   - Every research topic lives in a completely isolated, self-contained **Research Capsule** directory (`<project_name>.arproj/`).
   - **FORBIDDEN**: Do NOT require external database daemons (no Postgres, Neo4j, Redis, Milvus, Qdrant, Chroma server). Use **SQLite (WAL mode + FTS5)** + **plain-text Markdown/JSON cards** + **SHA-256 content-addressed blobs**.
   - **Zero Absolute Paths**: Every internal pointer inside `*.arproj/` MUST use relative capsule URIs (`capsule://blackboard/L2/L2-001.md`, `capsule://blobs/sha256_...`). Copying or `git push/pull`-ing a `*.arproj/` folder to another computer MUST allow seamless `resume`.

5. **Zero-Hallucination Promotion Gate (Hard Sandbox + Fresh-Context Critic)**
   - Exploration branches work in private draft space (`L0`).
   - Nothing enters Blackboard `L2` (Verified Assets) directly from an explorer agent.
   - Every candidate asset MUST pass:
     1. **Deterministic Verification Sandbox** (Python symbolic/high-precision numerical execution, optional Lean 4 / Z3, reproducible script hash); AND
     2. **Independent Adversarial Critic Agent** executed in a **brand-new isolated context** (never sharing the author's conversation history), tasked with checking hidden assumptions, writing counterexample probes, and issuing a strict JSON verdict (`PROMOTE_L2` or `REJECT_TO_L_NEG`).

6. **Visual-First Interface (Local Web Workbench → Tauri Desktop Installer)**
   - Primary UX is a rich **Visual Web Workbench** (multi-project launcher, live interactive exploration tree with node drawer, KaTeX math rendering, inline numerical plot/image gallery, Blackboard DAG inspector, local `references/` upload, model pinning panel, run/pause/resume controls).
   - Structured from Day 1 so the exact same frontend + core backend wraps cleanly into a **Tauri v2 Desktop Installer** (`.msi`/`.exe`, `.dmg`, `.AppImage`) via GitHub Actions Releases.

---

## 2. Target Runtime Environment & Tech Stack

Verified baseline on the initial development host (Windows 11):
- **Found locally**: `Python 3.13.9`, `uv 0.9.4`, `Node.js v22.20.0`, `pnpm 10.19.0`, `git`, `docker`, `codex-cli 0.178.0` (`codex.ps1`).
- **Not installed locally (MUST be optional / gracefully auto-detected at runtime)**: `rustc`/`cargo` (used in Phase 5 / GitHub Actions for Tauri packaging), `agy` (Antigravity CLI), `lean`, `pdflatex`/`xelatex`/`tectonic`.

### Chosen Stack
- **Backend / Orchestration Core (`core/`)**:
  - Python `>=3.12` managed by `uv` (`pyproject.toml`, hatchling/uv build backend).
  - `FastAPI` + `uvicorn` (REST API + WebSocket live event stream).
  - `SQLite 3` (built-in `sqlite3` / `aiosqlite`) in `WAL` mode + `FTS5` for local references & blackboard full-text search.
  - `Pydantic v2` for all data models, JSON schemas, and config validation.
  - `PyYAML` for `manifest.yaml` & Markdown frontmatter.
  - `pypdf` (or `pymupdf` / `pdfplumber` — prefer `pypdf` for pure-Python zero-C-build portability) for extracting text from local `references/*.pdf`.
  - Scientific sandbox baseline packages (installed in sandbox env or project extras): `sympy`, `mpmath`, `numpy`, `scipy`, `matplotlib`.
- **Frontend Workbench (`web/`)**:
  - `React 19` + `TypeScript` + `Vite` + `Tailwind CSS`.
  - `@xyflow/react` (React Flow) + `dagre` (or `elkjs`) for live interactive Exploration Tree & Blackboard DAG visualization.
  - `katex` + `react-markdown` + `remark-math` + `rehype-katex` for native LaTeX math rendering.
  - `lucide-react` for clean iconography.
- **Desktop Packaging (`desktop/` + `.github/workflows/release.yml`)**:
  - Tauri v2 skeleton wrapping `web/dist` and launching the compiled Python sidecar (`PyInstaller` / `Nuitka` or bundled `uv` runtime). Must NOT block local Web Workbench development when `rustc` is absent.

---

## 3. Repository Structure (Monorepo Layout)

```text
d:\AutoResearch\
├── SPEC.md                              # This engineering specification
├── README.md                            # Quickstart, architecture overview, cross-machine guide
├── pyproject.toml                       # Python workspace & autoresearch package metadata (uv)
├── uv.lock                              # Locked Python dependencies
├── core/
│   └── autoresearch/
│       ├── __init__.py
│       ├── cli.py                       # Minimal launcher CLI: `serve`, `new`, `run`, `pause`, `resume`, `pack`, `doctor`
│       ├── config.py                    # Global machine config (`~/.autoresearch/machine.yaml`) & capability detection
│       ├── models/
│       │   ├── manifest.py              # Project manifest, pinned model config, budget limits
│       │   ├── tree.py                  # BranchNode, NodeStatus, EpistemicMove, Edge
│       │   ├── blackboard.py            # BlackboardCard (L1/L2/L-Neg), WantItem, DependencyEdge
│       │   ├── events.py                # Event Sourcing log models & WebSocket payloads
│       │   └── verdicts.py              # Structured JSON outputs for Director, Worker, Harvester, Critic
│       ├── storage/
│       │   ├── capsule.py               # `.arproj` creation, validation, open, pack/unpack, relative URI resolver
│       │   ├── db.py                    # SQLite WAL connection, DDL migrations, atomic checkpoint transactions
│       │   ├── blackboard_fs.py         # Dual-write sync: Markdown+YAML files <-> SQLite index & FTS5
│       │   ├── blobs.py                 # SHA-256 content-addressed storage for plots, matrices, counterexamples
│       │   └── references.py            # Local `references/` scanner (PDF/MD/TEX/TXT) + SQLite FTS5 chunker
│       ├── backends/
│       │   ├── base.py                  # `AgentBackend` protocol, strict pinning, normalized errors
│       │   ├── codex_cli.py             # Official `codex exec` adapter (subscription & API, Windows-safe)
│       │   ├── agy_cli.py               # Official `agy -p` Antigravity CLI adapter (subscription & API)
│       │   ├── http_api.py              # OpenAI-compatible & Gemini HTTP API adapter (strict model pin)
│       │   └── registry.py              # Backend factory + doctor probe
│       ├── tools/
│       │   ├── registry.py              # Runtime capability detector & tool manifest generator
│       │   ├── python_sandbox.py        # Isolated Python runner (timeout, memory guard, plot auto-capture)
│       │   ├── exa_search.py            # Online Exa semantic literature search client
│       │   ├── ref_search.py            # Local `references/` FTS5 search tool
│       │   ├── formal_verifiers.py      # Optional Lean 4 / Z3 runner plugin (graceful skip if missing)
│       │   └── latex_runner.py          # Optional tectonic / xelatex / pdflatex compile helper for subagents
│       ├── engine/
│       │   ├── prompts.py               # Thin, high-leverage system prompts (Director, Explorer, Critic, Harvester, Synthesizer, Manuscript)
│       │   ├── scheduler.py             # MCTS (UCB) + MAP-Elites niche diversity scheduler & Want-List matcher
│       │   ├── guardrails.py            # Strict pinning check, fail-fast error handler, stagnation & budget watchdogs
│       │   ├── critic.py                # Fresh-context independent adversarial verifier + sandbox check
│       │   ├── runner.py                # Main unattended async loop, branch lifecycle state machine, atomic checkpoints
│       │   └── manuscript.py            # On-demand LaTeX Manuscript Subagent spawner (thin, model-native)
│       └── server/
│           ├── app.py                   # FastAPI app, CORS, static serving of `web/dist`
│           ├── routes_projects.py       # Multi-project CRUD, open, pack, import, references upload
│           ├── routes_engine.py         # Start, pause, resume, spawn manuscript, manual branch inspect
│           ├── routes_data.py           # Tree graph, Blackboard DAG, blobs/images serving, logs
│           ├── routes_system.py         # Machine doctor (detected CLIs/tools), backend config test
│           └── ws.py                    # WebSocket broadcaster for real-time UI updates
├── web/
│   ├── package.json                     # pnpm frontend workspace
│   ├── vite.config.ts
│   ├── tsconfig.json
│   └── src/
│       ├── main.tsx
│       ├── App.tsx
│       ├── api/                         # Typed REST + WebSocket hooks
│       ├── components/
│       │   ├── ProjectLauncher.tsx      # Isolated `.arproj` project manager (create/open/import/pack)
│       │   ├── TopControlBar.tsx        # Start/Pause/Resume, Pinned Model indicator, Budget & Error banner
│       │   ├── ExplorationTreeView.tsx  # Live React Flow tree with status colors & epistemic badges
│       │   ├── NodeInspectorDrawer.tsx  # Full Markdown+KaTeX derivation, plot gallery, sandbox logs
│       │   ├── BlackboardView.tsx       # L2 / L-Neg / Want-List / L1 cards + dependency DAG + KaTeX
│       │   ├── ReferencesPanel.tsx      # Drag-and-drop local PDF/TEX/MD references + Exa status
│       │   ├── ArtifactsPanel.tsx       # Trigger LaTeX Manuscript Subagent + preview `.tex` / `.pdf`
│       │   └── SettingsModal.tsx        # Strict model pinning (Codex/AGY/API) & detected tools doctor
│       └── types/                       # Shared TS interfaces mirroring Pydantic models
├── desktop/                             # Tauri v2 desktop wrapper config (ready for CI / Rust hosts)
│   ├── src-tauri/
│   │   ├── tauri.conf.json
│   │   ├── Cargo.toml
│   │   └── src/main.rs
├── docker/
│   └── sandbox.Dockerfile               # Optional reproducible scientific sandbox (Python + SymPy + mpmath + TeX)
├── tests/
│   ├── unit/                            # Storage, SQLite WAL, capsule portability, scheduler, strict pinning
│   ├── integration/                     # MockBackend full unattended loop, Want-List wake-up, crash/resume
│   └── e2e/                             # Real FastAPI API + WebSocket + Python sandbox verification tests
└── .github/
    └── workflows/
        ├── ci.yml                       # Python pytest + Frontend tsc/build
        └── release.yml                  # Cross-platform GitHub Releases (Win .msi/.exe, macOS .dmg, Linux .AppImage)
```

---

## 4. Machine Config vs. Isolated Research Capsule (`.arproj`)

### 4.1 Global Machine Configuration (`~/.autoresearch/machine.yaml`)
Lives strictly on the local host (NEVER committed into or copied with a project capsule).

```yaml
schema_version: 1
default_workspace_dir: "D:/ResearchVaults"
recent_projects:
  - path: "D:/ResearchVaults/ns-singularity.arproj"
    last_opened_at: "2026-12-20T14:00:00Z"
backends:
  codex_cli:
    binary: "codex"              # Auto-resolved via PATH; overridable
    auth_mode: "subscription"    # "subscription" (strips conflicting OPENAI_API_KEY) | "api_key"
  agy_cli:
    binary: "agy"                # Auto-resolved via PATH; overridable
    auth_mode: "subscription"
  http_api:
    base_url: ""
    api_key_env: "OPENAI_API_KEY"
tools:
  exa_api_key_env: "EXA_API_KEY"
  sandbox_mode: "local_venv"     # "local_venv" | "docker"
  docker_image: "autoresearch-sandbox:latest"
  max_parallel_workers: 2        # Hardware-local; auto-recomputed on machine migration
```

### 4.2 Self-Contained Research Capsule (`<slug>.arproj/`)
Every research topic is 100% isolated inside its own folder. Moving this folder to another computer transfers the entire research brain.

```text
<slug>.arproj/
├── manifest.yaml                # Topic definition, axioms/barriers, strict pinned models, budget
├── state.sqlite                 # Authoritative relational state, WAL event log, FTS5 indexes
├── blackboard/
│   ├── L1/                      # Conjectures / empirical observations (`L1-001.md`)
│   ├── L2/                      # Verified lemmas / theorems / laws (`L2-001.md`)
│   ├── L-Neg/                   # Refuted routes / counterexamples / obstructions (`NEG-001.md`)
│   └── want_list/               # Open subgoals / blockers waiting for wake-up (`WANT-001.md`)
├── branches/
│   └── <branch_id>/
│       ├── brief.md             # Branch hypothesis & epistemic move
│       ├── notes.md             # Derivation trace (L0 private workspace)
│       ├── scripts/             # Symbolic / numerical probe scripts
│       └── outputs/             # Execution logs & generated plots (also hashed into blobs/)
├── references/                  # Optional user-supplied local PDFs / TeX / Markdown notes
├── artifacts/                   # Subagent-authored LaTeX manuscripts, PDFs, repro bundles
└── blobs/                       # SHA-256 content-addressed binary assets (`.png`, `.svg`, `.npz`)
```

#### `manifest.yaml` Schema
```yaml
schema_version: 1
project_id: "proj_01J..."
name: "NS-SelfSimilar-Singularity"
created_at: "2026-12-20T14:10:00Z"

problem:
  title: "Explore unstable self-similar blow-up mechanisms in 3D incompressible Navier-Stokes"
  statement: |
    Starting from first principles of the 3D incompressible Navier-Stokes equations...
  success_criteria:
    - "Identify novel mathematical reformulations or self-similar ansatz structures"
    - "Provide verified symbolic estimates or high-precision numerical profiles with residual < 1e-10"
  initial_axioms: []             # Populated/refined by First-Principles Formalizer step
  known_barriers: []             # Literature barrier map

# STRICT MODEL PINNING — NO FALLBACK ALLOWED
model_policy:
  strict_pin: true               # MUST remain true; invariant enforced in code
  halt_on_error: true            # Stop cleanly and checkpoint on any quota/rate/provider error
  default:
    backend: "codex_cli"         # "codex_cli" | "agy_cli" | "http_api"
    model: "gpt-5.3-codex"       # Exact user-specified model identifier
    reasoning_effort: "high"     # "low" | "medium" | "high" | "xhigh" | null
  role_overrides:                # Optional per-role strict pin (null = inherit default)
    director: null
    explorer: null
    critic: null
    harvester: null
    synthesizer: null
    manuscript: null
    literature: null
  branch_overrides: {}          # Existing branch ID -> role -> exact pin. Omit empty entries.

execution:
  max_iterations: 100
  max_wall_hours: 24.0
  branch_timeout_seconds: 900
  sandbox_timeout_seconds: 120
  sandbox_memory_mb: 4096
  enabled_tools:
    python_sandbox: true
    exa_search: true
    local_references: true
    lean4: "auto"                # "auto" | true | false
    z3: "auto"
    latex_compile: "auto"
```

---

## 5. SQLite Database Schema (`state.sqlite`)

SQLite MUST be initialized with:
```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA synchronous = NORMAL;
```

### 5.1 Core Tables DDL

```sql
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
```

---

## 6. Model Backend Adapter Layer (`core/autoresearch/backends/`)

### 6.1 Unified Protocol (`base.py`)

```python
class BackendErrorKind(str, Enum):
    RATE_LIMITED = "rate_limited"
    QUOTA_EXHAUSTED = "quota_exhausted"
    AUTH_FAILED = "auth_failed"
    MODEL_UNAVAILABLE = "model_unavailable"
    TIMEOUT = "timeout"
    SUBPROCESS_FAILED = "subprocess_failed"
    SCHEMA_VIOLATION = "schema_violation"

class BackendError(Exception):
    def __init__(self, kind: BackendErrorKind, message: str, backend: str, model: str, stderr: str = ""): ...

class AgentInvocation(BaseModel):
    role: str
    prompt: str
    system_prompt: str
    workdir: Path
    sandbox_mode: Literal["read-only", "workspace-write"] = "read-only"
    output_schema: dict | None = None          # JSON Schema dict for structured output
    attached_images: list[Path] = []           # Plots/figures passed to vision-capable models
    timeout_seconds: int = 900

class AgentResult(BaseModel):
    raw_text: str
    structured_json: dict | None = None
    backend: str
    model: str                                 # Exact pinned model used
    duration_seconds: float
    events_log: list[dict] = []

class AgentBackend(Protocol):
    async def check_health(self) -> dict: ...
    async def invoke(self, spec: ModelPinSpec, req: AgentInvocation, on_stream: Callable[[dict], Awaitable[None]] | None = None) -> AgentResult: ...
```

### 6.2 `codex_cli` Adapter (Verified Against `codex-cli 0.178.0`)

- **Windows Subprocess Safety**: Resolve executable via `shutil.which(binary)`. On Windows, if the resolved path ends in `.ps1`, invoke `["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", resolved_path, ...]` or prefer sibling `codex.cmd` via `cmd /c` with proper argument list escaping — NEVER concatenate untrusted prompt text into a shell string. Pipe prompt via `stdin` using `-`!
- **Exact CLI Arguments**:
  ```text
  codex exec
    -m <spec.model>
    [-c model_reasoning_effort=<spec.reasoning_effort>]
    -s <req.sandbox_mode>               # "read-only" for Critic/Director, "workspace-write" for Explorer/Manuscript
    -C <req.workdir>
    --ephemeral
    --skip-git-repo-check
    --json
    [--output-schema <temp_schema.json>]
    [-i <img1> -i <img2> ...]
    -o <temp_last_message.txt>
    -                                   # Read prompt from stdin
  ```
- **Subscription Mode Environment Hygiene**: When `auth_mode == "subscription"`, explicitly construct subprocess `env` by removing `OPENAI_API_KEY` and `CODEX_API_KEY` so Codex CLI uses the user's logged-in ChatGPT subscription cleanly.
- **Error Classification**: Parse JSONL events & stderr for HTTP 429 / rate-limit / usage-limit / auth errors -> raise `BackendError(kind=...)` immediately. **Zero fallback**.

### 6.3 `agy_cli` Adapter (Antigravity CLI)

- **Exact CLI Arguments**:
  ```text
  agy -p -                              # Or pass prompt via stdin / temp prompt flag per installed agy --help
    --output-format json
    --sandbox
    [--model <spec.model>]              # Only pass model flag if supported by detected agy version; verify in check_health()
  ```
- Inspect `agy --help` inside `check_health()` and report clean availability in the UI Doctor panel if `agy` is not yet installed on PATH.
- Parse rate-limit / quota / auth errors strictly -> raise `BackendError` -> immediate fail-fast checkpoint stop.

### 6.4 `http_api` Adapter (OpenAI-Compatible & Gemini API)

- Supports standard `/v1/chat/completions` (OpenAI, DeepSeek, local Ollama/vLLM) and Gemini REST API.
- Sends exact pinned `model` and optional `reasoning_effort`.
- Never silently retries with a different model. On 429/401/403/5xx (after at most 2 short transport retries for transient network drops on the **same** model), raises `BackendError` -> clean halt.

---

## 7. Orchestration Engine & State Machine (`core/autoresearch/engine/`)

### 7.1 High-Level Unattended Loop (`runner.py`)

```text
START / RESUME (project_path):
  1. Acquire exclusive file lock `<capsule>/.lock` (prevents two runners touching same `.arproj`).
  2. Load `manifest.yaml` & `state.sqlite`. Verify `model_policy.strict_pin == True`.
  3. Recovery Check: Any branch left in `ACTIVE` or `INTERRUPTED` from a prior crash/halt is reset cleanly to `PENDING` (its uncommitted scratch notes stay preserved in `branches/<id>/notes.md` for inspection, never committed to Blackboard).
  4. If `iteration == 0` (fresh project):
     -> Run `AXIOM_INIT` step (First-Principles Formalizer):
        - Queries Exa (if enabled) + local `references/` to map **Known Barriers** (NOT solutions to copy).
        - Outputs `initial_axioms`, `known_barriers`, `hidden_assumptions`, and seeds 2–4 initial diverse root branches (e.g., Reformulation, Toy-Model/Probe, Obstruction Break).
        - Commits atomically to `state.sqlite`.
  5. MAIN LOOP while `status == RUNNING` and `iteration < max_iterations` and `wall_time < max_wall_hours`:
     a. Check graceful pause flag -> if set, commit state `PAUSED` and break.
     b. **Want-List Wake-Up Pass**: Check if newly promoted L2 cards match any `OPEN` Want-Item -> if matched, mark Want-Item `SATISFIED`, wake `HIBERNATED` requester branch -> `PENDING` with priority boost, and optionally enqueue a `SYNTHESIS` branch.
     c. **Periodic Director Review** (every `K = 5` iterations or when `stagnation_counter >= 4`):
        - Director reads compact Blackboard DAG digest (L2 + L-Neg + Want-List) + Tree summary.
        - Can adjust niche priorities, spawn a `SYNTHESIS` crossover branch, prune dead-ends, or declare `COMPLETED` if success criteria are satisfied.
     d. **Scheduler Selection (`scheduler.py`)**:
        - Uses **UCB1 + MAP-Elites Niche Diversity** to pick the next `PENDING` branch(es):
          `score(b) = ucb_value(b) + c * sqrt(ln(N + 1) / (visits(b) + 1)) + niche_diversity_bonus(b)`
        - Guarantees underrepresented epistemic niches retain exploration budget (never tunnel-visions down one path).
     e. **Branch Execution (`Explorer Agent`)**:
        - Pulls **only relevant** Blackboard cards (top-K via FTS5 + explicit dependency cards + open Want-Items) to prevent context flooding.
        - Gives Explorer its isolated `branches/<id>/` directory + access to the **Tool Belt** (Python Sandbox, Exa Search, Local `references/` search, optional Lean4/Z3).
        - Explorer outputs structured JSON (`ExplorerOutput`):
          - `outcome`: `"SPAWN_CHILDREN" | "SUBMIT_CANDIDATE" | "BLOCKED_NEEDS_WANT" | "DEAD_END" | "CONTINUE"`
          - `candidate_cards`: list of candidate L1/L2 lemmas, laws, or algorithms + repro script paths
          - `child_branches`: optional sub-branches (`1.1`, `1.2`, ...) with hypotheses & epistemic moves
          - `want_items`: optional mathematical/physical gaps blocking this branch
          - `summary_markdown`: concise reasoning summary (LaTeX math supported)
     f. **Hard Verification + Independent Red-Team Critic Gate** (for every candidate targeting L2):
        - Step 1 (Deterministic): Re-execute `repro_script_uri` in a fresh isolated Python Sandbox (or Lean 4 / Z3). Capture stdout, stderr, exit code, and SHA-256 hash of generated plots/files.
        - Step 2 (Adversarial Critic): Spawn a **brand-new isolated Critic session** with ONLY the candidate card, repro script, deterministic sandbox output, and relevant existing Blackboard cards. Critic may run its own counterexample script in the sandbox.
        - Critic returns `CriticVerdict`:
          - `PROMOTE_L2`: Atomically write `blackboard/L2/<id>.md`, index in `blackboard_cards` & `blackboard_fts`, add DAG edges, reset `stagnation_counter = 0`.
          - `DOWNGRADE_L1`: Empirical sign interesting but not rigorously proved; store in `L1/`.
          - `REJECT_TO_L_NEG`: Store precise failure root cause & counterexample in `blackboard/L-Neg/<id>.md`.
     g. **Post-Mortem Byproduct Harvester** (whenever a branch ends in `DEAD_END` or `PRUNED`):
        - Runs a lightweight Harvester pass over `branches/<id>/` to extract any locally valid lemmas, useful helper code, or exact obstruction boundaries. Salvaged lemmas go through Step (f) before entering L2; obstructions enter L-Neg.
     h. **Atomic Checkpoint**: Increment `iteration`, commit all DB updates + event log, broadcast WebSocket delta to UI.
  6. ON ANY `BackendError` (Rate Limit, Quota, Auth, Fatal Model Error):
     - Roll back uncommitted transaction; mark active branch `INTERRUPTED`;
     - Write `RUN_HALTED_ON_ERROR` event + set `run_state.status = 'PAUSED_ON_ERROR'`;
     - Broadcast error banner to UI via WebSocket; release `.lock` and exit cleanly.
```

### 7.2 On-Demand LaTeX Manuscript Subagent (`manuscript.py`)
Triggered either by the user clicking **"生成 LaTeX 论文"** in the UI or optionally when the Director marks the project `COMPLETED`:
- Spawns a single normal subagent (pinned to `role_overrides.manuscript` or `default`) inside `capsule://artifacts/manuscript_<timestamp>/`.
- Provides it read access to `blackboard/L2/`, `blackboard/L-Neg/`, `blobs/` (plots with captions), and `references/` citations.
- Gives it a thin, clean prompt: *"Synthesize our verified Blackboard L2 discoveries and plots into a publication-grade LaTeX paper (`main.tex`), accurately stating all assumptions and citing only verified references. If a LaTeX compiler (`tectonic`/`xelatex`/`pdflatex`) is available, compile and fix any errors until `main.pdf` builds cleanly."*
- **Zero rigid template machinery** — full expressive freedom for the frontier model.

---

## 8. Tool Belt Specification (`core/autoresearch/tools/`)

All tools are exposed cleanly to agents (either via helper CLI commands callable inside the sandbox, e.g., `python -m autoresearch.tools.cli ...`, or structured tool calls depending on backend) so both CLI-based agents (`codex exec`, `agy`) and HTTP API agents can invoke them seamlessly!

1. **Isolated Python Scientific Sandbox (`python_sandbox.py`)**
   - Executes agent scripts in `branches/<id>/` with strict `timeout_seconds` and resource bounds.
   - Pre-injects a lightweight matplotlib hook / post-run directory diff so any newly generated `.png` / `.svg` / `.pdf` figures in `outputs/` are automatically hashed into `blobs/`, registered in the `blobs` table, and displayed immediately in the Web Workbench!
   - Optional Docker mode (`sandbox_mode: "docker"`) mounts only the branch workspace (read-write) and `blackboard/` (read-only) with `--network=none` for full isolation.
2. **Exa Online Literature Search (`exa_search.py`)**
   - Calls Exa Search API (`https://api.exa.ai/search`) using `EXA_API_KEY` (configurable in Machine Settings).
   - Supports filtering academic domains (`arxiv.org`, `scholar.google.com`, `aps.org`, `nature.com`, etc.), returning clean title, URL, publication date, and highlighted excerpts.
   - Gracefully reports `disabled (missing EXA_API_KEY)` if unconfigured.
3. **Local References Search (`ref_search.py` + `references.py`)**
   - Watches/scans `<capsule>/references/` for `.pdf`, `.tex`, `.md`, `.txt`.
   - Extracts text in ~1,200-char overlapping chunks with page/section labels into `state.sqlite`'s `ref_chunks_fts` (SQLite FTS5).
   - Agent calls `ref_search(query, top_k=6)` to pull exact passages & citations from user-provided textbooks, papers, or private drafts.
4. **Optional Formal & LaTeX Tools (`formal_verifiers.py`, `latex_runner.py`)**
   - Auto-detected on startup via `shutil.which`:
     - `lean` / `lake` (Lean 4 proof verification)
     - `z3` (Python `z3-solver` import check)
     - `tectonic` / `xelatex` / `pdflatex` (LaTeX compilation)
   - Shown clearly in the UI **System Doctor** panel with green/gray badges; missing optional tools never crash the app.

---

## 9. REST & WebSocket API Contract (`core/autoresearch/server/`)

### REST Endpoints
- `GET /api/system/doctor` — Returns detected backends (`codex`, `agy`, `http_api`), optional tools (`lean`, `z3`, `latex`, `docker`, `exa`), OS/CPU/GPU summary.
- `GET/PUT /api/system/config` — Read/update `~/.autoresearch/machine.yaml`.
- `GET /api/projects` — List recent isolated `.arproj` projects with live status & summary metrics.
- `POST /api/projects` — Create a new isolated `.arproj` capsule (with topic statement + pinned model config).
- `POST /api/projects/open` — Register/open an existing `.arproj` directory copied from another machine.
- `POST /api/projects/{id}/pack` — Export portable `.zip` archive of the `.arproj` capsule (ensuring WAL checkpoint flush first!).
- `POST /api/projects/import` — Unpack a `.zip` capsule into local workspace dir and open it.
- `POST /api/projects/{id}/run` — Start or resume unattended research loop.
- `POST /api/projects/{id}/pause` — Request graceful pause after current atomic step.
- `POST /api/projects/{id}/manuscript` — Spawn on-demand LaTeX Manuscript Subagent.
- `PUT /api/projects/{id}/model-policy` — Compare `expected` and replace the full `policy` in one operation. Branch settings can target the branch's explorer or synthesizer, critic, and harvester. Organizers inherit the corresponding author's current setting. Explicit `restart: true` interrupts all in-flight research for this project and resumes from checkpoints.
- `GET /api/projects/{id}/tree` — Full Exploration Tree nodes + edges + run_state.
- `GET /api/projects/{id}/branches/{branch_id}` — Detailed notes, scripts, logs, and linked plot blobs.
- `GET /api/projects/{id}/blackboard` — All L1 / L2 / L-Neg cards, DAG dependency edges, and Want-List items.
- `GET /api/projects/{id}/references` & `POST /api/projects/{id}/references/upload` — Manage & re-index local PDF/MD/TEX references.
- `GET /api/projects/{id}/artifacts` — List generated LaTeX manuscripts, PDFs, and download links.
- `GET /api/projects/{id}/blobs/{sha256}` — Serve plot images (`.png`/`.svg`), PDFs, or raw numerical files.
- `WS /ws/projects/{id}` — Real-time stream of `events` (tree updates, streaming agent logs, new plots, blackboard promotions, halt/error alerts).

---

## 10. Visual Web Workbench & Desktop Packaging (`web/` & `desktop/`)

### 10.1 Core Workbench Views
1. **Project Manager Sidebar / Home View**:
   - Card/list of isolated `.arproj` projects (strictly separated; switching projects switches API/WS scope completely).
   - Buttons: **+ New Topic**, **Open Folder**, **Import Portable Bundle (.zip)**, **Export Bundle**.
2. **Top Execution Control Bar**:
   - Displays **Pinned Model Badge** (e.g., `PINNED: codex_cli / gpt-5.3-codex (high) · No Fallback`).
   - Controls: **Start / Resume**, **Graceful Pause**, **Generate LaTeX Paper**, plus iteration & elapsed-time counters.
   - Prominent alert banner when `PAUSED_ON_ERROR` showing exact error cause & one-click **Resume from Checkpoint**.
3. **Interactive Exploration Tree View** (Default Center Tab):
   - React Flow DAG/Tree layout with distinct node colors for `ACTIVE`, `VERIFIED`, `HIBERNATED` (dashed border + waiting Want-ID badge), `PRUNED`, `INTERRUPTED`, and `SYNTHESIS` (multi-parent crossover edges).
   - Clicking any node opens the **Node Inspector Drawer**:
     - Rendered Markdown + **KaTeX math equations** (`$...$`, `$$...$$`);
     - **Inline Image / Plot Gallery** (click to zoom plots generated by numerical probes);
     - Expandable sandbox execution stdout/stderr & source scripts.
4. **Shared Blackboard View** (Center Tab 2):
   - Sub-tabs: **L2 Verified Assets**, **L-Neg Obstructions & Counterexamples**, **Want-List Bounties**, **L1 Conjectures**, plus a toggleable **Dependency DAG View**.
   - Every card shows KaTeX-rendered statement, explicit **Assumptions**, **Model Provenance**, verification badge, and linked plots/repro script.
5. **Local References & Artifacts View** (Center Tabs 3 & 4):
   - Drag-and-drop PDF/MD/TEX files into `references/` with instant FTS5 indexing status + search test bar; Exa online search indicator.
   - Artifacts list with side-by-side `.tex` source viewer + embedded `.pdf` viewer / download button.
6. **System Doctor & Settings Modal**:
   - Configure `codex_cli`, `agy_cli`, `http_api`, `EXA_API_KEY`, sandbox mode, and view auto-detected tool availability.

### 10.2 GitHub Release Packaging Strategy
- **Local Dev & Immediate Usage (No Rust Required)**: `uv run autoresearch serve` starts FastAPI + serves built `web/dist` and opens `http://127.0.0.1:8420` automatically in the user's browser.
- **GitHub Releases CI (`.github/workflows/release.yml`)**:
  - Builds standalone Python backend binary (PyInstaller) per OS (`windows-latest`, `macos-latest`, `ubuntu-latest`).
  - Bundles `web/dist` + backend sidecar into **Tauri v2** native installers (`.msi`/`.exe`, `.dmg`, `.AppImage`) and publishes them automatically on git tag `v*`.

---

## 11. Implementation Milestones & Verification Gates

Implement strictly in order. Do NOT move to the next milestone until all verification commands for the current milestone pass cleanly.

### Milestone 1 — Capsule Storage, SQLite WAL & Portability Foundation
- **Deliverables**: `pyproject.toml`, Pydantic models (`models/`), `.arproj` capsule manager (`storage/capsule.py`), SQLite WAL + FTS5 schema (`storage/db.py`), Markdown↔SQLite Blackboard sync (`storage/blackboard_fs.py`), SHA-256 blob store (`storage/blobs.py`), local `references/` PDF/MD/TEX indexer (`storage/references.py`).
- **Verification**:
  - `uv run pytest tests/unit/test_storage.py tests/unit/test_portability.py`
  - **Portability Test**: Create a capsule in `tmp_dir_A`, populate branches/cards/blobs/references, pack to `.zip`, delete `tmp_dir_A`, unpack into `tmp_dir_B` with a completely different path, verify 100% of URIs, FTS5 queries, and state restore cleanly with zero absolute-path leaks.

### Milestone 2 — Strict-Pinned Backends & Tool Belt
- **Deliverables**: `backends/` (`codex_cli`, `agy_cli`, `http_api`, `MockBackend` for tests), `tools/` (`python_sandbox` with plot auto-capture & timeout enforcement, `exa_search`, `ref_search`, optional `formal_verifiers` & `latex_runner`), `config.py` doctor probe.
- **Verification**:
  - `uv run pytest tests/unit/test_backends.py tests/unit/test_tools.py`
  - Explicitly test:
    1. `strict_pin` violation or rate-limit/429 error from backend MUST raise `BackendError` without attempting any fallback model;
    2. `python_sandbox` captures a generated `matplotlib` `.png` into `blobs/` and kills infinite-loop scripts cleanly on timeout;
    3. `codex_cli` command builder generates exact Windows-safe argv matching `codex-cli 0.178.0` flags and strips `OPENAI_API_KEY` in subscription mode.

### Milestone 3 — Unattended Orchestration Loop, Red-Team Critic & Crash Recovery
- **Deliverables**: `engine/` (`prompts.py`, `scheduler.py` UCB+MAP-Elites, `guardrails.py`, `critic.py`, `runner.py`, `manuscript.py`).
- **Verification**:
  - `uv run pytest tests/integration/test_loop.py` using deterministic `MockBackend`:
    1. Full unattended multi-iteration cycle: `AXIOM_INIT` → diverse branches → Branch B blocks and posts `WANT-001` & enters `HIBERNATED` → Branch A proves a lemma verified by real `python_sandbox` + fresh-context `Critic` → enters `L2` → automatically matches `WANT-001` and wakes Branch B → `SYNTHESIS` crossover branch runs.
    2. Dead-end branch triggers `Harvester` -> extracts obstruction into `L-Neg`.
    3. Simulated `RATE_LIMITED` error mid-branch -> uncommitted draft is NOT written to Blackboard, `run_state.status == 'PAUSED_ON_ERROR'`, subsequent `resume()` continues cleanly from exact checkpoint.

### Milestone 4 — FastAPI Server & Visual Local Web Workbench
- **Deliverables**: `server/` (REST + WebSocket + static serving), `web/` (full React+TS+Tailwind+React Flow+KaTeX workbench), `cli.py` (`autoresearch serve`, `new`, `pack`, `doctor`).
- **Verification**:
  - `cd web; pnpm install; pnpm tsc --noEmit; pnpm build`
  - `uv run pytest tests/e2e/test_server.py` (tests multi-project isolation: creating Project A & Project B, uploading PDF reference into A, verifying B cannot see A's cards/references/blobs; WebSocket event delivery; serving rendered plot blobs).
  - Manual/headless smoke test: `uv run autoresearch serve --no-browser` returns HTTP 200 for `/` and `/api/system/doctor`.

### Milestone 5 — Packaging & GitHub Release Infrastructure
- **Deliverables**: `desktop/src-tauri/` valid Tauri v2 configuration, `docker/sandbox.Dockerfile`, `.github/workflows/ci.yml`, `.github/workflows/release.yml`, comprehensive `README.md`.
- **Verification**:
  - Validate YAML syntax of workflows, verify `uv build` produces clean wheel/sdist, run full `uv run pytest` + `pnpm build` green across the entire repository.

---

## 12. Explicit Anti-Patterns (DO NOTs for the Implementing Agent)

- **DO NOT** introduce Postgres, Neo4j, Redis, RabbitMQ, Chroma, Qdrant, or any external daemon required to run locally.
- **DO NOT** implement silent model fallback, model auto-downgrade, or automatic provider switching on rate-limit/errors. Always fail fast, checkpoint atomically, and pause cleanly.
- **DO NOT** hardcode discipline-specific branch pipelines (e.g., "physics regularization branch", "ML hyperparameter branch"). Keep all exploration moves domain-agnostic.
- **DO NOT** build a bespoke LaTeX AST/template engine. Writing LaTeX manuscripts is delegated to a standard subagent with read access to Blackboard/Blobs and an optional LaTeX compile command.
- **DO NOT** let Explorer agents write directly to `blackboard/L2/`. Every `L2` promotion MUST pass the isolated deterministic sandbox check + fresh-context independent `Critic` verdict.
- **DO NOT** store absolute filesystem paths inside `*.arproj/`. Every cross-reference must use `capsule://` relative URIs so folders remain 100% portable across Windows/macOS/Linux machines.
- **DO NOT** block Milestone 1–4 on missing `rustc`, `agy`, `lean`, or `pdflatex` on the local machine; treat them as capability-detected optional integrations.
