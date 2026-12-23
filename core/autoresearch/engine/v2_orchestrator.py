"""AutoResearch V2 Event-Driven Orchestrator (Plan B Hierarchical & Plan A Single Planner).

Single authoritative capsule writer per project:
- No SQL write transaction ever spans a model call, sandbox run, or network search.
- Non-dependent branches, searches, verifications, harvests, and direction leads proceed concurrently.
- Strict model pinning, fail-fast backend error halting, and graceful Drain semantics are preserved.
"""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ..models.blackboard import BlackboardCard, DependencyEdge, WantItem
from ..models.tree import BranchNode, research_role
from ..models.v2 import (
    ResearchResultBody,
    ScopeDecisionOutput,
    SearchJobSpec,
    SubmissionEnvelope,
)
from ..models.verdicts import AxiomInitOutput, BranchProposal, DirectorOutput, ExplorerOutput
from ..storage.blackboard_fs import promote_card, save_card, save_want
from ..storage.capsule import insert_branch, manifest_bytes, resolve_uri
from ..storage.db import decode_row, emit, stage_write, state, transaction, utcnow
from ..storage.migrations import GLOBAL_SCOPE_ID, ensure_v2_bootstrap
from .acceptance import compute_four_axis_status, evaluate_acceptance, sync_acceptance_items
from .critic import evaluate
from .delivery import accept_report, commit_action, enqueue_inbox, read_inbox
from .dependencies import evaluate_task_dependencies, notify_target_resolved
from .evidence import (
    assemble_context,
    open_challenge,
    record_context_citations,
    register_claim,
)
from .guardrails import (
    Budget,
    bump_run_epoch,
    checkpoint,
    clean,
    get_checkpoint,
    get_policy_version,
    halt,
)
from .progress import Drain, Progress, clear_step
from .resources import (
    FairDirectionScheduler,
    MachineLedger,
    PoolAllocator,
    reserve_project_ticket,
    settle_project_ticket,
)
from .scheduler import relevant_cards, resolve_lineage
from .scopes import (
    close_scope,
    create_scope,
    get_scope,
    handoff_scope,
    pause_scope,
    resolve_live_recipient,
    resume_scope,
    update_scope_memory,
)
from .search_jobs import execute_search_job, match_cross_direction, request_search


def _next_id(db, table: str, prefix: str) -> str:
    ids = {r[0] for r in db.execute(f"SELECT id FROM {table} WHERE id LIKE ?", (prefix + "%",))}
    i = 1
    while f"{prefix}{i:03d}" in ids:
        i += 1
    return f"{prefix}{i:03d}"


def _spawn_branch_and_task(
    ctx,
    proposal: BranchProposal,
    *,
    parent_branch_id: str | None = None,
    owner_scope_id: str = GLOBAL_SCOPE_ID,
    requested_by: str = GLOBAL_SCOPE_ID,
    create_direction_scope: bool = False,
) -> tuple[str, str, str]:
    """Insert a branch, optional child direction scope, and its READY task. Returns (bid, scope_id, task_id)."""
    db = ctx.db
    arch = ctx.manifest.execution.architecture
    resolved = resolve_lineage(db, proposal, parent_branch_id)
    if parent_branch_id:
        i = 1
        while db.execute(
            "SELECT 1 FROM branches WHERE id=?", (f"{parent_branch_id}.{i}",)
        ).fetchone():
            i += 1
        bid = f"{parent_branch_id}.{i}"
    else:
        bid = _next_id(db, "branches", "B-")
    node = BranchNode(
        id=bid,
        parent_id=parent_branch_id,
        **resolved.model_dump(exclude={"depends_on", "parent_id"}),
    )
    insert_branch(ctx.root, db, node)
    if parent_branch_id:
        db.execute(
            """INSERT OR IGNORE INTO branch_cards(branch_id,card_id)
               SELECT ?,card_id FROM branch_cards WHERE branch_id=?""",
            (bid, parent_branch_id),
        )
        db.execute(
            """INSERT OR IGNORE INTO branch_cards(branch_id,card_id)
               SELECT ?,id FROM blackboard_cards WHERE source_branch_id=? AND tier='L2'""",
            (bid, parent_branch_id),
        )
    db.executemany(
        "INSERT OR IGNORE INTO branch_cards VALUES(?,?)",
        [(bid, x) for x in resolved.depends_on],
    )

    scope_id = owner_scope_id
    if create_direction_scope and arch.mode == "v2_hierarchical" and arch.max_scope_depth >= 1:
        scope = create_scope(
            db,
            GLOBAL_SCOPE_ID,
            root_branch_id=bid,
            mandate={
                "title": proposal.title,
                "hypothesis": proposal.hypothesis,
                "niche_tag": proposal.niche_tag,
                "scope_conditions": [],
            },
            weight=max(0.1, float(proposal.priority_score) * 2.0),
            max_depth=arch.max_scope_depth,
        )
        scope_id = scope["scope_id"]

    now = utcnow()
    task_id = f"T-{bid}"
    db.execute(
        """INSERT OR IGNORE INTO tasks(
            task_id, branch_id, owner_scope_id, requested_by, task_kind, task_version,
            status, experiment_id, replicate_id, purpose, question, task_namespace,
            priority, created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, 1, 'READY', ?, 'rep-1', 'explore', ?, 'main', ?, ?, ?)""",
        (
            task_id,
            bid,
            scope_id,
            requested_by,
            node.epistemic_move.value,
            f"EXP-{bid}",
            node.hypothesis,
            float(node.priority_score),
            now,
            now,
        ),
    )
    return bid, scope_id, task_id


def _sync_active(db) -> None:
    active = [
        row[0] for row in db.execute("SELECT id FROM branches WHERE status='ACTIVE' ORDER BY id")
    ]
    db.execute(
        "UPDATE run_state SET active_branch_ids_json=?,updated_at=?", (json.dumps(active), utcnow())
    )


def _commit_card_and_claim(ctx, fields: dict, depends_on: list[str], role: str) -> str:
    """Persist blackboard card and mirror into V2 claim_revisions + claim_supports."""
    prefix = {"L_NEG": "NEG-", "L1": "L1-", "L2": "L2-"}[fields["tier"]]
    card = BlackboardCard(id=_next_id(ctx.db, "blackboard_cards", prefix), **fields)
    edges = [
        DependencyEdge(card_id=card.id, depends_on_id=target)
        for target in dict.fromkeys(depends_on)
    ]
    if critic := card.verification_evidence.get("critic"):
        emit(ctx.db, "CRITIC_VERDICT", critic, card.source_branch_id, "critic")
    if card.tier == "L2":
        promote_card(ctx.root, ctx.db, card, edges)
    else:
        save_card(ctx.root, ctx.db, card, edges)
    emit(
        ctx.db,
        "CARD_PROMOTED" if card.tier == "L2" else "CARD_ADDED",
        {"card_id": card.id, "tier": card.tier},
        card.source_branch_id,
        role,
    )
    validity = (
        "VALID"
        if card.tier == "L2" and card.verification_status == "CRITIC_APPROVED"
        else "RETRACTED"
        if card.tier == "L_NEG"
        else "UNVERIFIED"
    )
    supports = (
        [{"premise_refs": list(dict.fromkeys(depends_on)), "source_group_id": card.source_branch_id or "default"}]
        if depends_on
        else []
    )
    register_claim(
        ctx.db,
        card.id,
        card.id,
        card.statement,
        revision=1,
        claim_type=card.card_type,
        scope_conditions=[*card.assumptions, *([card.scope_boundary] if card.scope_boundary else [])],
        evidence_bundle=card.verification_evidence.get("bundle") or {},
        supports=supports,
        verification_rule_version="v2",
        validity_status=validity,
        task_namespace="main",
    )
    return card.id


def _reconcile_on_startup(db) -> int:
    """Mark stale LEASED/RUNNING attempts from prior run_epochs as UNCERTAIN (§16.5)."""
    now = utcnow()
    cur = db.execute(
        """UPDATE attempts SET status='UNCERTAIN', finished_at=COALESCE(finished_at, ?)
           WHERE status IN ('LEASED', 'RUNNING')""",
        (now,),
    )
    db.execute(
        """UPDATE tasks SET status='READY', updated_at=?
           WHERE status IN ('LEASED', 'RUNNING')""",
        (now,),
    )
    db.execute(
        "UPDATE branches SET status='PENDING', updated_at=? WHERE status IN ('ACTIVE', 'INTERRUPTED')",
        (now,),
    )
    db.execute("UPDATE verification_jobs SET status='PENDING', updated_at=? WHERE status='RUNNING'", (now,))
    db.execute("UPDATE search_jobs SET status='PENDING', updated_at=? WHERE status='RUNNING'", (now,))
    return int(cur.rowcount)


def _index_version(db) -> str:
    rows = db.execute("SELECT id, sha256 FROM ref_documents ORDER BY id").fetchall()
    if not rows:
        return "empty"
    import hashlib

    raw = json.dumps([dict(r) for r in rows], sort_keys=True)
    return hashlib.sha256(raw.encode("utf8")).hexdigest()[:16]


class V2Coordinator:
    """Manages active V2 async tasks for a single Runner session."""

    def __init__(self, runner, ctx, budget: Budget):
        self.runner = runner
        self.ctx = ctx
        self.budget = budget
        self.arch = ctx.manifest.execution.architecture
        self.scheduler = FairDirectionScheduler()
        self.pool = PoolAllocator(ctx.config.tools.max_parallel_workers, self.arch.pools)
        self.ledger: MachineLedger | None = None
        if self.arch.machine_hard_cap:
            self.ledger = MachineLedger()
        self.wakeup = asyncio.Event()
        self.task_handles: dict[str, asyncio.Task] = {}
        self.active_scopes: set[str] = set()
        self.pending_card_verifications: dict[str, dict] = {}
        self.run_epoch = 0

    def update_capacity(self, count: int) -> None:
        self.pool = PoolAllocator(count, self.arch.pools)
        self.wakeup.set()

    def cancel_task(self, task_id: str) -> bool:
        """Request cancellation of a single running task without halting siblings (§16.6)."""
        now = utcnow()
        with transaction(self.ctx.db):
            self.ctx.db.execute(
                "UPDATE tasks SET status='CANCEL_REQUESTED', updated_at=? WHERE task_id=? AND status IN ('READY','LEASED','RUNNING','WAITING')",
                (now, task_id),
            )
            emit(self.ctx.db, "TASK_CANCELLED", {"task_id": task_id})
        handle = self.task_handles.get(task_id)
        if handle and not handle.done():
            handle.cancel()
            return True
        with transaction(self.ctx.db):
            self.ctx.db.execute(
                "UPDATE tasks SET status='CANCELLED', updated_at=? WHERE task_id=? AND status='CANCEL_REQUESTED'",
                (utcnow(), task_id),
            )
        return False

    def pause_scope_by_id(self, scope_id: str, reason: str = "manual") -> dict:
        with transaction(self.ctx.db):
            res = pause_scope(self.ctx.db, scope_id, reason)
        self.wakeup.set()
        return res

    def resume_scope_by_id(self, scope_id: str) -> dict:
        with transaction(self.ctx.db):
            res = resume_scope(self.ctx.db, scope_id)
        self.wakeup.set()
        return res

    async def _initialize_v2(self) -> None:
        db = self.ctx.db
        self.ctx.progress.check()
        self.ctx.progress.start("init")
        problem = self.ctx.manifest.problem
        # Do NOT block on global literature survey before AXIOM_INIT (§15.1)!
        with TemporaryDirectory() as tmp:
            init = await self.ctx.ask(
                "director",
                {
                    "step": "AXIOM_INIT",
                    "problem": problem.model_dump(),
                    "literature_leads": [],
                    "v2_mode": self.arch.mode,
                },
                AxiomInitOutput,
                Path(tmp),
            )
        with transaction(db):
            for key in ("initial_axioms", "known_barriers", "hidden_assumptions"):
                setattr(problem, key, list(dict.fromkeys(getattr(problem, key) + getattr(init, key))))
            stage_write(db, self.ctx.root / "manifest.yaml", manifest_bytes(self.ctx.manifest))
            for proposal in init.branches:
                _spawn_branch_and_task(
                    self.ctx,
                    proposal,
                    create_direction_scope=True,
                )
            # Optional non-blocking background overview search subscribed by S-GLOBAL.
            enabled = self.ctx.manifest.execution.enabled_tools
            has_local = bool(
                enabled.local_references
                and db.execute("SELECT 1 FROM ref_documents LIMIT 1").fetchone()
            )
            if self.arch.async_literature and has_local:
                request_search(
                    db,
                    project_id=self.ctx.manifest.project_id,
                    scope_id=GLOBAL_SCOPE_ID,
                    task_id=None,
                    spec=SearchJobSpec(
                        query=problem.title,
                        question=problem.statement,
                        allowed_sources=["local"],
                    ),
                    index_version=_index_version(db),
                )
            checkpoint(db, "initialized", True)
            db.execute("DELETE FROM checkpoints WHERE key IN ('inflight','next_action')")
            db.execute(
                "UPDATE run_state SET status='RUNNING',updated_at=? WHERE status='INITIALIZING'",
                (utcnow(),),
            )
            self.budget.save()
            emit(db, "AXIOM_INIT", problem.model_dump(), actor_role="director")

    def _next_pending_search(self) -> str | None:
        row = self.ctx.db.execute(
            "SELECT job_id FROM search_jobs WHERE status='PENDING' ORDER BY created_at ASC LIMIT 1"
        ).fetchone()
        return row[0] if row else None

    def _next_pending_verification(self) -> dict | None:
        row = self.ctx.db.execute(
            "SELECT * FROM verification_jobs WHERE status='PENDING' ORDER BY created_at ASC LIMIT 1"
        ).fetchone()
        return decode_row(row) if row else None

    def _next_decision_scope(self) -> dict | None:
        """Select an ACTIVE scope with unhandled CRITICAL/HIGH inbox items (at most 1 active call per scope)."""
        if self.arch.mode == "v2_hierarchical":
            rows = [
                decode_row(r)
                for r in self.ctx.db.execute(
                    """SELECT s.*, count(i.id) AS urgent
                       FROM scopes s
                       JOIN inbox_items i ON i.scope_id = s.scope_id
                       WHERE s.status='ACTIVE'
                         AND i.status IN ('PENDING','READ')
                         AND i.priority IN ('CRITICAL','HIGH')
                       GROUP BY s.scope_id
                       ORDER BY max(CASE i.priority WHEN 'CRITICAL' THEN 2 WHEN 'HIGH' THEN 1 ELSE 0 END) DESC,
                                s.depth DESC, min(i.id) ASC"""
                )
            ]
        else:
            rows = [
                decode_row(r)
                for r in self.ctx.db.execute(
                    """SELECT s.*, count(i.id) AS urgent
                       FROM scopes s
                       JOIN inbox_items i ON i.scope_id = s.scope_id
                       WHERE s.scope_id=? AND s.status='ACTIVE'
                         AND i.status IN ('PENDING','READ')
                         AND i.priority IN ('CRITICAL','HIGH')
                       GROUP BY s.scope_id""",
                    (GLOBAL_SCOPE_ID,),
                )
            ]
        for row in rows:
            if row["scope_id"] not in self.active_scopes:
                return row
        return None

    async def _run_research_task(self, task: dict) -> None:
        db = self.ctx.db
        task_id = task["task_id"]
        bid = task["branch_id"]
        scope_id = task["owner_scope_id"]
        attempt_id = f"ATT-{uuid4().hex[:10]}"
        op_id = f"op:{attempt_id}"
        child = replace(self.ctx, progress=None)
        child.progress = Progress(child, self.budget, bid)

        try:
            row = db.execute("SELECT * FROM branches WHERE id=?", (bid,)).fetchone()
            if not row:
                return
            branch = decode_row(row)
            role = research_role(branch["epistemic_move"])
            pin = self.ctx.manifest.model_policy.for_role(role, bid)

            # Atomic lease & budget reservation.
            with transaction(db):
                child.progress.check(role, bid)
                cur_policy = get_policy_version(db)
                if self.ledger is not None:
                    cap = self.ctx.config.tools.machine_budget_caps.get("call_slot")
                    self.ledger.reserve(
                        op_id, self.ctx.manifest.project_id, "research", 1.0, cap, unit="call_slot"
                    )
                reserve_project_ticket(db, op_id, scope_id, "research", "call_slot", 1.0)
                lease_epoch = (
                    int(
                        db.execute(
                            "SELECT coalesce(max(lease_epoch), 0) FROM attempts WHERE task_id=?",
                            (task_id,),
                        ).fetchone()[0]
                    )
                    + 1
                )
                now = utcnow()
                db.execute(
                    """INSERT INTO attempts(
                        attempt_id, task_id, experiment_id, replicate_id, purpose,
                        lease_epoch, run_epoch, status, policy_version,
                        author_backend, author_model, author_effort, started_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, 'RUNNING', ?, ?, ?, ?, ?)""",
                    (
                        attempt_id,
                        task_id,
                        task.get("experiment_id") or f"EXP-{bid}",
                        task.get("replicate_id") or "rep-1",
                        task.get("purpose") or "explore",
                        lease_epoch,
                        self.run_epoch,
                        cur_policy,
                        pin.backend,
                        pin.model,
                        pin.reasoning_effort,
                        now,
                    ),
                )
                db.execute(
                    "UPDATE tasks SET status='RUNNING', updated_at=? WHERE task_id=?",
                    (now, task_id),
                )
                db.execute(
                    "UPDATE branches SET status='ACTIVE', updated_at=? WHERE id=?",
                    (now, bid),
                )
                child.progress.start("branch", bid)
                _sync_active(db)
                emit(db, "STEP_STARTED", {**pin.model_dump(), "task_id": task_id, "attempt_id": attempt_id}, bid, role)

            # Assemble budgeted, retraction-safe context (§14.1, V06).
            notes_path = resolve_uri(self.ctx.root, branch["workspace_uri"] + "/notes.md")
            past = notes_path.read_text(encoding="utf8") if notes_path.is_file() else ""
            v2_ctx = assemble_context(
                db,
                self.ctx.root,
                branch,
                scope_id,
                directed_wants=bool(self.arch.directed_context),
            )
            parents = [
                dict(
                    db.execute(
                        "SELECT id,title,hypothesis,summary FROM branches WHERE id=?", (pid,)
                    ).fetchone()
                )
                for pid in dict.fromkeys([branch["parent_id"], *branch["merged_from"]])
                if pid
            ]
            # Record provenance of premises entering this call (V06).
            citations = [
                {"evidence_ref": c["id"], "use_kind": "USED_AS_BASIS"}
                for c in v2_ctx["usable_premises"]
            ]
            if citations:
                with transaction(db):
                    record_context_citations(
                        db,
                        attempt_id,
                        citations,
                        branch_id=bid,
                        scope_id=scope_id,
                    )

            cards = v2_ctx["usable_premises"] if self.arch.directed_context else relevant_cards(db, branch)
            data = {
                "step": "EXPLORE",
                "problem": self.ctx.manifest.problem.model_dump(),
                "branch": branch,
                "previous_notes": "" if v2_ctx["tainted_session_revoked"] else past[-10000:],
                "parents": parents,
                "cards": cards,
                "retracted_notices": v2_ctx["retracted_notices"],
                "critical_challenges": v2_ctx["critical_challenges"],
                "failure_memory": v2_ctx["failure_memory"],
                "literature_leads": [],
                "open_wants": v2_ctx["open_wants"],
                "omitted_ids": v2_ctx["omitted_ids"],
            }
            work = resolve_uri(self.ctx.root, branch["workspace_uri"] + "/draft")
            work.mkdir(exist_ok=True)
            for name in ("scripts", "outputs"):
                resolve_uri(self.ctx.root, branch["workspace_uri"] + "/draft/" + name).mkdir(exist_ok=True)

            output = await child.ask(role, data, ExplorerOutput, work, bid)
            summary = clean(output.summary_markdown, self.ctx.root, self.ctx.config)

            # Save notes atomically.
            with transaction(db):
                stage_write(db, notes_path, (past + "\n\n" + summary).strip().encode("utf8"))

            # Map ExplorerOutput -> SubmissionEnvelope for idempotent V2 delivery.
            outcome_map = {
                "SUBMIT_CANDIDATE": "supported",
                "SPAWN_CHILDREN": "partial",
                "BLOCKED_NEEDS_WANT": "blocked",
                "DEAD_END": "refuted",
                "CONTINUE": "partial",
            }
            finding_id = f"F-{bid}-{lease_epoch}"
            body = ResearchResultBody(
                task_outcome=outcome_map[output.outcome],
                question=branch["hypothesis"],
                observed=[summary[:500]],
                interpretation=summary,
                candidate_cards=output.candidate_cards,
                child_branches=output.child_branches,
                want_items=output.want_items,
                summary_markdown=summary,
            )
            env = SubmissionEnvelope(
                attempt_id=attempt_id,
                submission_id=f"SUB-{attempt_id}-final",
                stage="final",
                finding_id=finding_id,
                revision=1,
                body=body,
                t0_ready_at=None,  # Never fabricate T0=T1 when backend doesn't report T0.
                lease_epoch=lease_epoch,
                run_epoch=self.run_epoch,
                policy_version=cur_policy,
                author_pin=pin.model_dump(mode="json"),
                replicate_id=task.get("replicate_id") or "rep-1",
                scope_id=scope_id,
                task_id=task_id,
                branch_id=bid,
            )

            # Handle low-tier candidates directly; queue L2 candidates for independent verification pool!
            non_l2_prepared = []
            l2_items = []
            for item in output.candidate_cards:
                if item.tier == "L2":
                    l2_items.append(item)
                else:
                    fields = await evaluate(child, bid, item, role, cards)
                    non_l2_prepared.append((fields, item.depends_on, role))

            with transaction(db):
                if self.budget.failed:
                    raise Drain("failed")
                db.execute("DELETE FROM checkpoints WHERE key IN (?,?)", (f"inflight:{bid}", f"next_action:{bid}"))
                receipt = accept_report(self.ctx.root, db, env)
                for fields, deps, arole in non_l2_prepared:
                    _commit_card_and_claim(child, fields, deps, arole)

                # Attach L2 candidate metadata to verification job(s) created or create one per card.
                for idx, item in enumerate(l2_items):
                    card_fid = f"{finding_id}-C{idx+1}" if len(l2_items) > 1 else finding_id
                    if len(l2_items) > 1:
                        from .verification import enqueue_verification

                        vjob = enqueue_verification(
                            db,
                            finding_id=card_fid,
                            revision=1,
                            replicate_id=task.get("replicate_id") or "rep-1",
                            purpose="promote_l2",
                        )
                    else:
                        vjob = receipt.get("verification_job")
                    if vjob:
                        self.pending_card_verifications[vjob["job_id"]] = {
                            "branch_id": bid,
                            "scope_id": scope_id,
                            "role": role,
                            "item": item,
                            "relevant": cards,
                        }

                for prop in output.child_branches:
                    _spawn_branch_and_task(
                        child,
                        prop,
                        parent_branch_id=bid,
                        owner_scope_id=scope_id,
                        requested_by=scope_id,
                        create_direction_scope=False,
                    )
                wants = []
                for wprop in output.want_items:
                    want = WantItem(
                        id=_next_id(db, "want_items", "WANT-"),
                        requester_branch_id=bid,
                        **wprop.model_dump(),
                    )
                    save_want(self.ctx.root, db, want)
                    emit(db, "WANT_CREATED", {"want_id": want.id}, bid, role)
                    wants.append(want.id)

                # Enqueue non-blocking HARVEST task on dead-end instead of stalling sibling commits (§20).
                if output.outcome == "DEAD_END" and self.arch.async_harvest:
                    htask_id = f"T-HARVEST-{bid}-{lease_epoch}"
                    now = utcnow()
                    db.execute(
                        """INSERT OR IGNORE INTO tasks(
                            task_id, branch_id, owner_scope_id, requested_by, task_kind,
                            status, experiment_id, purpose, question, priority, created_at, updated_at
                        ) VALUES(?, ?, ?, ?, 'HARVEST', 'READY', ?, 'harvest', ?, 0.6, ?, ?)""",
                        (htask_id, bid, scope_id, scope_id, f"EXP-{bid}", f"Harvest {bid}", now, now),
                    )

                b_status = {
                    "DEAD_END": "PRUNED",
                    "BLOCKED_NEEDS_WANT": "HIBERNATED",
                    "CONTINUE": "PENDING",
                    "SPAWN_CHILDREN": "SOLVED",
                    "SUBMIT_CANDIDATE": "SOLVED",
                }[output.outcome]
                t_status = {
                    "DEAD_END": "CLOSED",
                    "BLOCKED_NEEDS_WANT": "WAITING",
                    "CONTINUE": "READY",
                    "SPAWN_CHILDREN": "CLOSED",
                    "SUBMIT_CANDIDATE": "REPORTED",
                }[output.outcome]
                author = child.result_pins.get(role, pin)
                db.execute(
                    """UPDATE branches SET status=?, summary=?, updated_at=?, blocked_by_want_id=?,
                       provenance_backend=?, provenance_model=?, ucb_visits=ucb_visits+1
                       WHERE id=?""",
                    (
                        b_status,
                        summary,
                        utcnow(),
                        wants[0] if b_status == "HIBERNATED" else None,
                        author.backend,
                        author.model,
                        bid,
                    ),
                )
                db.execute(
                    "UPDATE tasks SET status=?, updated_at=? WHERE task_id=?",
                    (t_status, utcnow(), task_id),
                )
                db.execute(
                    "UPDATE run_state SET iteration=iteration+1, updated_at=?",
                    (utcnow(),),
                )
                settle_project_ticket(db, op_id, 1.0)
                if self.ledger is not None:
                    self.ledger.settle(op_id, 1.0)
                _sync_active(db)
                self.budget.save()
                emit(
                    db,
                    "STEP_COMMITTED",
                    {"status": b_status, "iteration": state(db)["iteration"], "task_id": task_id},
                    bid,
                    role,
                )
                if self.arch.cross_direction_matching and output.outcome in ("DEAD_END", "BLOCKED_NEEDS_WANT"):
                    match_cross_direction(
                        db,
                        source_event_id=receipt.get("event_seq") or 0,
                        source_scope_id=scope_id,
                        source_evidence_ref=finding_id,
                        trigger_kind="indistinguishable_explanations" if output.outcome == "DEAD_END" else "repeated_stall",
                        public_problem_card={
                            "subject": branch["title"],
                            "observable": branch["hypothesis"],
                            "conditions": summary[:240],
                        },
                    )
        except asyncio.CancelledError:
            with transaction(db):
                db.execute(
                    "UPDATE attempts SET status='CANCELLED', finished_at=? WHERE attempt_id=?",
                    (utcnow(), attempt_id),
                )
                db.execute(
                    "UPDATE tasks SET status='CANCELLED', updated_at=? WHERE task_id=? AND status IN ('RUNNING','CANCEL_REQUESTED')",
                    (utcnow(), task_id),
                )
                db.execute(
                    "UPDATE branches SET status='PENDING', updated_at=? WHERE id=? AND status='ACTIVE'",
                    (utcnow(), bid),
                )
                settle_project_ticket(db, op_id, 0.0)
                if self.ledger is not None:
                    self.ledger.release(op_id)
                _sync_active(db)
            raise
        except Drain as exc:
            if not self.budget.failed and not self.budget.stop_reason:
                self.budget.stop_reason = str(exc)
            with transaction(db):
                db.execute(
                    "UPDATE tasks SET status='READY', updated_at=? WHERE task_id=? AND status='RUNNING'",
                    (utcnow(), task_id),
                )
                db.execute(
                    "UPDATE branches SET status='PENDING', updated_at=? WHERE id=? AND status='ACTIVE'",
                    (utcnow(), bid),
                )
                db.execute("UPDATE run_state SET status='PAUSING' WHERE status='RUNNING'")
                settle_project_ticket(db, op_id, 0.0)
                if self.ledger is not None:
                    self.ledger.release(op_id)
                _sync_active(db)
                emit(db, "BRANCH_SAVED", {"reason": str(exc)}, bid)
        except Exception as exc:  # noqa: BLE001 - fail-fast halt on real backend errors
            if not self.budget.failed:
                self.budget.failed = True
                halt(child, exc, self.budget, bid)
                for h in list(self.task_handles.values()):
                    if h is not asyncio.current_task() and not h.done():
                        h.cancel()
        finally:
            self.pool.release("research")
            self.task_handles.pop(task_id, None)
            self.wakeup.set()

    async def _run_verification_job(self, vjob: dict, *, draining: bool = False) -> None:
        db = self.ctx.db
        job_id = vjob["job_id"]
        meta = self.pending_card_verifications.pop(job_id, None)
        v_key = f"verify:{job_id}"
        try:
            with transaction(db):
                db.execute(
                    "UPDATE verification_jobs SET status='RUNNING', updated_at=? WHERE job_id=?",
                    (utcnow(), job_id),
                )
            if meta is not None:
                bid = meta["branch_id"]
                scope_id = meta["scope_id"]
                child = replace(self.ctx, progress=None)
                if not draining:
                    child.progress = Progress(child, self.budget, v_key)
                    with transaction(db):
                        child.progress.start("verify", bid)
                fields = await evaluate(child, bid, meta["item"], meta["role"], meta["relevant"])
                with transaction(db):
                    clear_step(db, v_key)
                    card_id = _commit_card_and_claim(child, fields, meta["item"].depends_on, meta["role"])
                    promoted = fields["tier"] == "L2" and fields["verification_status"] == "CRITIC_APPROVED"
                    if promoted:
                        db.execute(
                            "UPDATE branches SET status='VERIFIED', ucb_value=1.0, updated_at=? WHERE id=?",
                            (utcnow(), bid),
                        )
                        db.execute(
                            "UPDATE run_state SET stagnation_counter=0, updated_at=?",
                            (utcnow(),),
                        )
                    db.execute(
                        "UPDATE verification_jobs SET status='COMPLETED', card_id=?, verdict_json=?, updated_at=? WHERE job_id=?",
                        (
                            card_id,
                            json.dumps({"tier": fields["tier"], "promoted": promoted}),
                            utcnow(),
                            job_id,
                        ),
                    )
                    seq = emit(
                        db,
                        "VERIFICATION_COMPLETED",
                        {"job_id": job_id, "card_id": card_id, "promoted": promoted},
                        bid,
                        "critic",
                    )
                    enqueue_inbox(
                        db,
                        resolve_live_recipient(db, scope_id) or GLOBAL_SCOPE_ID,
                        seq,
                        "VERIFICATION_COMPLETED",
                        "NORMAL" if promoted else "HIGH",
                        {"job_id": job_id, "card_id": card_id, "promoted": promoted},
                    )
                    notify_target_resolved(db, "verification_job", job_id, "SATISFIED", ref=card_id)
            else:
                with transaction(db):
                    clear_step(db, v_key)
                    db.execute(
                        "UPDATE verification_jobs SET status='COMPLETED', updated_at=? WHERE job_id=?",
                        (utcnow(), job_id),
                    )
                    notify_target_resolved(db, "verification_job", job_id, "SATISFIED", ref=job_id)
        except Drain:
            if meta is not None:
                self.pending_card_verifications[job_id] = meta
            with transaction(db):
                clear_step(db, v_key)
                db.execute(
                    "UPDATE verification_jobs SET status='PENDING', updated_at=? WHERE job_id=?",
                    (utcnow(), job_id),
                )
        except asyncio.CancelledError:
            with transaction(db):
                clear_step(db, v_key)
                db.execute(
                    "UPDATE verification_jobs SET status='PENDING', updated_at=? WHERE job_id=?",
                    (utcnow(), job_id),
                )
            raise
        except Exception as exc:  # noqa: BLE001
            if not self.budget.failed:
                self.budget.failed = True
                halt(self.ctx, exc, self.budget, meta["branch_id"] if meta else None)
                for h in list(self.task_handles.values()):
                    if h is not asyncio.current_task() and not h.done():
                        h.cancel()
        finally:
            self.pool.release("verification")
            self.task_handles.pop(job_id, None)
            self.wakeup.set()

    async def _run_search_job(self, job_id: str) -> None:
        try:
            await execute_search_job(self.ctx, job_id)
        finally:
            self.pool.release("search")
            self.task_handles.pop(job_id, None)
            self.wakeup.set()

    async def _run_harvest_task(self, task: dict) -> None:
        from ..models.verdicts import HarvesterOutput

        db = self.ctx.db
        task_id = task["task_id"]
        bid = task["branch_id"]
        h_key = f"harvest:{task_id}"
        try:
            row = db.execute("SELECT * FROM branches WHERE id=?", (bid,)).fetchone()
            if not row:
                return
            branch = decode_row(row)
            notes_path = resolve_uri(self.ctx.root, branch["workspace_uri"] + "/notes.md")
            child = replace(self.ctx, progress=None)
            child.progress = Progress(child, self.budget, h_key)
            with transaction(db):
                child.progress.start("harvest", bid)
                db.execute(
                    "UPDATE tasks SET status='RUNNING', updated_at=? WHERE task_id=?",
                    (utcnow(), task_id),
                )
            data = {
                "branch": branch,
                "reason": "DEAD_END",
                "private_notes": notes_path.read_text(encoding="utf8")[-16000:] if notes_path.is_file() else "",
                "scripts": [p.name for p in notes_path.parent.joinpath("scripts").glob("*")],
            }
            result = await child.ask("harvester", data, HarvesterOutput, notes_path.parent, bid)
            prepared = []
            cards = relevant_cards(db, branch)
            for item in result.candidate_cards:
                fields = await evaluate(child, bid, item, "harvester", cards)
                prepared.append((fields, item.depends_on, "harvester"))
            with transaction(db):
                clear_step(db, h_key)
                for fields, deps, role in prepared:
                    _commit_card_and_claim(child, fields, deps, role)
                db.execute(
                    "UPDATE tasks SET status='CLOSED', updated_at=? WHERE task_id=?",
                    (utcnow(), task_id),
                )
                emit(db, "HARVESTED", {"reason": "DEAD_END", "async": True}, bid, "harvester")
        except Drain as exc:
            if not self.budget.failed and not self.budget.stop_reason:
                self.budget.stop_reason = str(exc)
            with transaction(db):
                clear_step(db, h_key)
                db.execute(
                    "UPDATE tasks SET status='READY', updated_at=? WHERE task_id=? AND status='RUNNING'",
                    (utcnow(), task_id),
                )
        except asyncio.CancelledError:
            with transaction(db):
                clear_step(db, h_key)
                db.execute(
                    "UPDATE tasks SET status='CANCELLED', updated_at=? WHERE task_id=?",
                    (utcnow(), task_id),
                )
            raise
        except Exception as exc:  # noqa: BLE001
            if not self.budget.failed:
                self.budget.failed = True
                halt(self.ctx, exc, self.budget, bid)
        finally:
            self.pool.release("research")
            self.task_handles.pop(task_id, None)
            self.wakeup.set()

    async def _run_scope_lead(self, scope: dict) -> None:
        """Execute a Direction Lead or Global Planner decision over scoped pending inbox items."""
        db = self.ctx.db
        scope_id = scope["scope_id"]
        owner_epoch = int(scope["owner_epoch"])
        role = "director" if scope_id == GLOBAL_SCOPE_ID else "scope_lead"
        handle_key = f"SCOPE:{scope_id}"
        s_key = f"scope:{scope_id}"
        try:
            child = replace(self.ctx, progress=None)
            child.progress = Progress(child, self.budget, s_key)
            with transaction(db):
                items = read_inbox(db, scope_id, owner_epoch, limit=16)
                if items:
                    child.progress.start("scope", scope.get("root_branch_id"))
            if not items:
                return
            event_ids = [int(i["event_id"]) for i in items]
            with TemporaryDirectory(prefix="ar-scope-") as tmp:
                decision = await child.ask(
                    role,
                    {
                        "step": "SCOPE_DECIDE",
                        "scope": scope,
                        "inbox": items,
                        "problem": self.ctx.manifest.problem.model_dump(),
                    },
                    ScopeDecisionOutput,
                    Path(tmp),
                    scope.get("root_branch_id"),
                )
            with transaction(db):
                clear_step(db, s_key)
                if decision.memory_update:
                    update_scope_memory(
                        db,
                        scope_id,
                        decision.memory_update,
                        max(event_ids),
                        decision.memory_omissions,
                    )
                for action in decision.actions:
                    akey = action.action_key or f"{scope_id}:{owner_epoch}:{uuid4().hex[:8]}"
                    res = commit_action(
                        self.ctx.root,
                        db,
                        {
                            "scope_id": scope_id,
                            "owner_epoch": owner_epoch,
                            "mandate_version": scope["mandate_version"],
                            "action_key": akey,
                            "decision_kind": action.action_type,
                            "read_event_ids": decision.handled_event_ids or event_ids,
                            "decision_record": decision.decision_record.model_dump(mode="json")
                            if decision.decision_record
                            else None,
                            "reason": decision.summary_markdown[:240],
                        },
                        machine_ledger=self.ledger,
                        project_id=self.ctx.manifest.project_id,
                    )
                    if res["status"] != "COMMITTED":
                        continue
                    self._apply_scope_action(scope_id, action)
                # Ensure read items referenced by handled_event_ids are acknowledged even if actions == [].
                if not decision.actions:
                    commit_action(
                        self.ctx.root,
                        db,
                        {
                            "scope_id": scope_id,
                            "owner_epoch": owner_epoch,
                            "mandate_version": scope["mandate_version"],
                            "action_key": f"ack:{scope_id}:{owner_epoch}:{max(event_ids)}",
                            "decision_kind": "no_action",
                            "read_event_ids": decision.handled_event_ids or event_ids,
                            "reason": decision.summary_markdown[:240],
                        },
                    )
        except Drain as exc:
            if not self.budget.failed and not self.budget.stop_reason:
                self.budget.stop_reason = str(exc)
            with transaction(db):
                clear_step(db, s_key)
        except asyncio.CancelledError:
            with transaction(db):
                clear_step(db, s_key)
            raise
        except Exception as exc:  # noqa: BLE001
            if not self.budget.failed:
                self.budget.failed = True
                halt(self.ctx, exc, self.budget, scope.get("root_branch_id"))
        finally:
            self.active_scopes.discard(scope_id)
            self.pool.release("planning")
            self.task_handles.pop(handle_key, None)
            self.wakeup.set()

    def _apply_scope_action(self, scope_id: str, action) -> None:
        db = self.ctx.db
        p = action.payload or {}
        if action.action_type == "dispatch_task" and p.get("hypothesis"):
            prop = BranchProposal(
                title=p.get("title", "Follow-up"),
                hypothesis=p["hypothesis"],
                epistemic_move=p.get("epistemic_move", "DEEP_DERIVATION"),
                niche_tag=p.get("niche_tag", scope_id),
                merged_from=p.get("merged_from", []),
                depends_on=p.get("depends_on", []),
                priority_score=float(p.get("priority_score", 0.5)),
            )
            _spawn_branch_and_task(
                self.ctx,
                prop,
                parent_branch_id=p.get("parent_id"),
                owner_scope_id=scope_id,
                requested_by=scope_id,
                create_direction_scope=(scope_id == GLOBAL_SCOPE_ID and not p.get("parent_id")),
            )
        elif action.action_type == "request_search" and p.get("query"):
            request_search(
                db,
                project_id=self.ctx.manifest.project_id,
                scope_id=scope_id,
                task_id=p.get("task_id"),
                spec=SearchJobSpec(**p),
                index_version=_index_version(db),
            )
        elif action.action_type == "challenge_claim" and p.get("claim_id"):
            open_challenge(
                db,
                p["claim_id"],
                int(p.get("claim_revision", 1)),
                f"scope:{scope_id}",
                p.get("quantifier_target", ""),
                p.get("witness"),
                p.get("severity", "CRITICAL"),
            )
        elif action.action_type == "suspend_scope":
            pause_scope(db, scope_id, p.get("reason", "lead_suspended"))
        elif action.action_type == "close_scope":
            close_scope(db, scope_id, p.get("successor_scope_id"), p.get("reason", "lead_closed"))
        elif action.action_type == "handoff_scope" and p.get("new_owner"):
            handoff_scope(db, scope_id, p["new_owner"], p.get("reason", ""))
        elif action.action_type == "escalate_to_parent":
            scope = get_scope(db, scope_id)
            parent_id = (scope or {}).get("parent_scope_id") or GLOBAL_SCOPE_ID
            seq = emit(db, "SCOPE_ESCALATED", {"from_scope": scope_id, "payload": p})
            enqueue_inbox(db, parent_id, seq, "ESCALATION", "HIGH", {"from_scope": scope_id, **p})

    async def _final_review(self) -> bool:
        """Final global planner review gated by structured acceptance checks (§17.2)."""
        db = self.ctx.db
        acc = evaluate_acceptance(db)
        branches = [decode_row(r) for r in db.execute("SELECT * FROM branches ORDER BY id")]
        with transaction(db):
            self.ctx.progress.start("review")
        with TemporaryDirectory(prefix="ar-v2-review-") as tmp:
            result = await self.ctx.ask(
                "director",
                {
                    "step": "REVIEW",
                    "problem": self.ctx.manifest.problem.model_dump(),
                    "branches": branches,
                    "acceptance": acc,
                    "four_axis": compute_four_axis_status(db, self.ctx.manifest),
                },
                DirectorOutput,
                Path(tmp),
            )
        with transaction(db):
            clear_step(db)
            for proposal in result.branches:
                _spawn_branch_and_task(
                    self.ctx,
                    proposal,
                    parent_branch_id=proposal.parent_id,
                    owner_scope_id=GLOBAL_SCOPE_ID,
                    create_direction_scope=(proposal.parent_id is None),
                )
            emit(db, "DIRECTOR_REVIEW", result.model_dump(mode="json"), actor_role="director")
            if result.completed and not result.branches:
                # Never allow completion if bound claims have open CRITICAL challenges (§17.2).
                open_crit = db.execute(
                    "SELECT count(*) FROM claim_challenges WHERE status='OPEN' AND severity='CRITICAL'"
                ).fetchone()[0]
                if open_crit > 0:
                    checkpoint(db, "pause_reason", "open_critical_challenges")
                    db.execute(
                        "UPDATE run_state SET status='PAUSED',updated_at=?,active_branch_ids_json='[]'",
                        (utcnow(),),
                    )
                    emit(db, "RUN_PAUSED", {"reason": "open_critical_challenges"})
                    return True
                self.budget.save()
                db.execute(
                    "UPDATE run_state SET status='COMPLETED',updated_at=?,active_branch_ids_json='[]'",
                    (utcnow(),),
                )
                emit(db, "RUN_COMPLETED", {"reason": "director", "acceptance": acc["overall"]})
                return True
        return False

    async def run(self, *, resume: bool = False) -> dict:
        db = self.ctx.db
        with transaction(db):
            self.run_epoch = bump_run_epoch(db)
            ensure_v2_bootstrap(db, self.ctx.root)
            sync_acceptance_items(db, self.ctx.manifest.problem)
            _reconcile_on_startup(db)
            if self.ledger is not None:
                recovered = self.ledger.recover_all()
                if recovered["active_tickets"]:
                    emit(db, "MACHINE_LEDGER_RECOVERED", recovered)

        if not get_checkpoint(db, "initialized", False):
            await self._initialize_v2()

        try:
            while True:
                if self.budget.failed:
                    return state(db)
                self.ctx.progress.check()
                self.wakeup.clear()

                # 1. Dispatch Scope Lead / Global Planner for urgent inbox items (priority reserve).
                if self.pool.can_acquire("planning"):
                    scope = self._next_decision_scope()
                    if scope is not None:
                        self.pool.acquire("planning")
                        self.active_scopes.add(scope["scope_id"])
                        t = asyncio.create_task(self._run_scope_lead(scope), name=f"scope-{scope['scope_id']}")
                        self.task_handles[f"SCOPE:{scope['scope_id']}"] = t
                        await asyncio.sleep(0)
                        continue

                # 2. Dispatch independent verification jobs (priority over new exploratory forks).
                if self.pool.can_acquire("verification"):
                    vjob = self._next_pending_verification()
                    if vjob is not None:
                        self.pool.acquire("verification")
                        t = asyncio.create_task(self._run_verification_job(vjob), name=f"verify-{vjob['job_id']}")
                        self.task_handles[vjob["job_id"]] = t
                        await asyncio.sleep(0)
                        continue

                # 3. Dispatch background search jobs.
                if self.pool.can_acquire("search"):
                    sjob_id = self._next_pending_search()
                    if sjob_id is not None:
                        self.pool.acquire("search")
                        t = asyncio.create_task(self._run_search_job(sjob_id), name=f"search-{sjob_id}")
                        self.task_handles[sjob_id] = t
                        await asyncio.sleep(0)
                        continue

                # 4. Dispatch async harvest or research tasks (respecting remaining iteration limit).
                limit = self.ctx.manifest.execution.max_iterations
                current_iter = state(db)["iteration"]
                in_flight_research = sum(1 for k in self.task_handles if k.startswith("T-"))
                iter_budget_ok = limit is None or (current_iter + in_flight_research) < limit
                if iter_budget_ok and self.pool.can_acquire("research", allow_borrow=True):
                    harvest_row = db.execute(
                        "SELECT * FROM tasks WHERE status='READY' AND task_kind='HARVEST' ORDER BY created_at ASC LIMIT 1"
                    ).fetchone()
                    if harvest_row:
                        htask = decode_row(harvest_row)
                        self.pool.acquire("research", allow_borrow=True)
                        t = asyncio.create_task(self._run_harvest_task(htask), name=f"harvest-{htask['task_id']}")
                        self.task_handles[htask["task_id"]] = t
                        await asyncio.sleep(0)
                        continue
                    next_task = self.scheduler.select_next_task(db)
                    if next_task:
                        dep_stat, _ = evaluate_task_dependencies(db, next_task["task_id"])
                        if dep_stat == "SATISFIED":
                            self.pool.acquire("research", allow_borrow=True)
                            t = asyncio.create_task(
                                self._run_research_task(next_task),
                                name=f"research-{next_task['task_id']}",
                            )
                            self.task_handles[next_task["task_id"]] = t
                            await asyncio.sleep(0)
                            continue
                        if dep_stat == "WAITING":
                            with transaction(db):
                                db.execute(
                                    "UPDATE tasks SET status='WAITING', updated_at=? WHERE task_id=?",
                                    (utcnow(), next_task["task_id"]),
                                )
                            continue
                        if dep_stat == "UNSATISFIABLE":
                            with transaction(db):
                                db.execute(
                                    "UPDATE tasks SET status='WAITING', updated_at=? WHERE task_id=?",
                                    (utcnow(), next_task["task_id"]),
                                )
                                seq = emit(
                                    db,
                                    "DEPENDENCY_UNSATISFIABLE",
                                    {"task_id": next_task["task_id"]},
                                    next_task.get("branch_id"),
                                )
                                enqueue_inbox(
                                    db,
                                    resolve_live_recipient(db, next_task["owner_scope_id"]) or GLOBAL_SCOPE_ID,
                                    seq,
                                    "DEPENDENCY_UNSATISFIABLE",
                                    "HIGH",
                                    {"task_id": next_task["task_id"]},
                                )
                            continue

                # 5. If active tasks remain, wait for next event.
                if self.task_handles:
                    await self.wakeup.wait()
                    continue

                # 6. No active tasks and no ready tasks -> check for final review / clean stop.
                pending_ver = self._next_pending_verification()
                pending_srch = self._next_pending_search()
                if pending_ver or pending_srch:
                    await asyncio.sleep(0)
                    continue
                if await self._final_review():
                    return state(db)
                # Final review added no branches and did not complete -> pause with explicit reason.
                ready_any = db.execute(
                    "SELECT 1 FROM tasks WHERE status='READY' LIMIT 1"
                ).fetchone()
                if not ready_any:
                    with transaction(db):
                        self.budget.save()
                        checkpoint(db, "pause_reason", "no_pending_branches")
                        db.execute(
                            "UPDATE run_state SET status='PAUSED',updated_at=?,active_branch_ids_json='[]'",
                            (utcnow(),),
                        )
                        emit(db, "RUN_PAUSED", {"reason": "no_pending_branches"})
                    return state(db)
        except Drain as pause:
            self.budget.stop_reason = self.budget.stop_reason or str(pause)
            if self.task_handles:
                await asyncio.gather(*self.task_handles.values(), return_exceptions=True)
            # Drain any pending L2 verification jobs triggered before the iteration boundary so
            # completed candidates don't sit orphaned when the project pauses cleanly.
            while not self.budget.failed and (vjob := self._next_pending_verification()):
                self.pool.acquire("verification")
                await self._run_verification_job(vjob, draining=True)
            if not self.budget.failed:
                self.ctx.progress.pause(self.budget.stop_reason)
        finally:
            for handle in list(self.task_handles.values()):
                if not handle.done() and not handle.cancelling():
                    handle.cancel()
            if self.task_handles:
                await asyncio.gather(*self.task_handles.values(), return_exceptions=True)
        return state(db)


async def run_v2(runner, ctx, budget: Budget, *, resume: bool = False) -> dict:
    coord = V2Coordinator(runner, ctx, budget)
    runner.active_coordinator = coord
    try:
        return await coord.run(resume=resume)
    finally:
        runner.active_coordinator = None
