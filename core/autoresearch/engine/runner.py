"""A single writer per capsule. No SQL write transaction spans a model call."""

import asyncio
import json
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock

from ..config import load_config
from ..models.blackboard import BlackboardCard, DependencyEdge, WantItem
from ..models.tree import BranchNode, research_role
from ..models.verdicts import (
    AxiomInitOutput,
    BranchProposal,
    DirectorOutput,
    ExplorerOutput,
    HarvesterOutput,
)
from ..storage.blackboard_fs import promote_card, save_card, save_want
from ..storage.capsule import insert_branch, manifest_bytes, resolve_uri, sync_capsule
from ..storage.db import (
    atomic_write,
    connect,
    decode_row,
    emit,
    stage_write,
    state,
    transaction,
    utcnow,
)
from .critic import evaluate
from .guardrails import Budget, checkpoint, clean, get_checkpoint, halt, verify_policy
from .literature import brief, survey_if_due
from .progress import Drain, Progress, clear_step, migrate_branch
from .prompts import Context
from .scheduler import director_digest, match_wants, relevant_cards, resolve_lineage, select_branch


def _next(db, table, prefix):
    ids = {r[0] for r in db.execute(f"SELECT id FROM {table} WHERE id LIKE ?", (prefix + "%",))}
    i = 1
    while f"{prefix}{i:03d}" in ids:
        i += 1
    return f"{prefix}{i:03d}"


def _spawn(ctx, proposal: BranchProposal, parent=None):
    db = ctx.db
    original = proposal
    proposal = resolve_lineage(db, proposal, parent)
    if parent:
        i = 1
        while db.execute("SELECT 1 FROM branches WHERE id=?", (f"{parent}.{i}",)).fetchone():
            i += 1
        bid = f"{parent}.{i}"
    else:
        bid = _next(db, "branches", "B-")
    node = BranchNode(
        id=bid, parent_id=parent, **proposal.model_dump(exclude={"depends_on", "parent_id"})
    )
    insert_branch(ctx.root, db, node)
    if proposal != original:
        emit(
            db,
            "BRANCH_LINEAGE_RESOLVED",
            {
                "parent_id": parent,
                "original_sources": original.merged_from,
                "merged_from": node.merged_from,
                "epistemic_move": node.epistemic_move,
                "message": (
                    f"只有一个来源 {parent}，保留原任务，按深入推导执行。"
                    if node.epistemic_move == "DEEP_DERIVATION"
                    else "综合来源已核对：" + "、".join(node.merged_from)
                ),
            },
            bid,
        )
    if parent:
        db.execute(
            """INSERT OR IGNORE INTO branch_cards(branch_id,card_id)
                    SELECT ?,card_id FROM branch_cards WHERE branch_id=?""",
            (bid, parent),
        )
        db.execute(
            """INSERT OR IGNORE INTO branch_cards(branch_id,card_id)
                    SELECT ?,id FROM blackboard_cards WHERE source_branch_id=? AND tier='L2'""",
            (bid, parent),
        )
    db.executemany(
        "INSERT OR IGNORE INTO branch_cards VALUES(?,?)", [(bid, x) for x in proposal.depends_on]
    )
    return bid


def _wake(ctx):
    db = ctx.db
    with transaction(db):
        for want, card in match_wants(db):
            bid = want.requester_branch_id
            want.status = "SATISFIED"
            want.satisfied_by_card_id = card.id
            want.updated_at = utcnow()
            save_want(ctx.root, db, want)
            db.execute("INSERT OR IGNORE INTO branch_cards VALUES(?,?)", (bid, card.id))
            emit(db, "WANT_MATCHED", {"want_id": want.id, "card_id": card.id}, bid)
            other = db.execute(
                "SELECT id FROM want_items WHERE requester_branch_id=? AND status='OPEN' ORDER BY id",
                (bid,),
            ).fetchone()
            if other:
                db.execute("UPDATE branches SET blocked_by_want_id=? WHERE id=?", (other[0], bid))
                continue
            woke = db.execute(
                """UPDATE branches SET status='PENDING', priority_score=priority_score+2,
                  blocked_by_want_id=NULL,updated_at=? WHERE status='HIBERNATED' AND id=?""",
                (utcnow(), bid),
            )
            if woke.rowcount:
                emit(db, "BRANCH_WOKEN", {"card_id": card.id}, bid)
                if card.source_branch_id and card.source_branch_id != bid:
                    _spawn(
                        ctx,
                        BranchProposal(
                            title=f"Synthesis · {want.title}",
                            hypothesis=f"Test whether {card.id} closes {want.formal_gap}",
                            epistemic_move="SYNTHESIS",
                            niche_tag=f"crossover-{bid}",
                            merged_from=[bid, card.source_branch_id],
                            depends_on=[card.id],
                        ),
                    )


async def _initialize(ctx, budget):
    ctx.progress.check()
    ctx.progress.start("init")
    problem = ctx.manifest.problem
    # Preserve the exact input of a previously checkpointed initialization.
    background = ctx.progress.step.get("barriers", {"literature_leads": brief(ctx.db)})
    with TemporaryDirectory() as tmp:
        init = await ctx.ask(
            "director",
            {
                "step": "AXIOM_INIT",
                "problem": problem.model_dump(),
                **background,
            },
            AxiomInitOutput,
            Path(tmp),
        )
    with transaction(ctx.db):
        clear_step(ctx.db)
        for key in ("initial_axioms", "known_barriers", "hidden_assumptions"):
            setattr(problem, key, list(dict.fromkeys(getattr(problem, key) + getattr(init, key))))
        stage_write(ctx.db, ctx.root / "manifest.yaml", manifest_bytes(ctx.manifest))
        for proposal in init.branches:
            _spawn(ctx, proposal)
        checkpoint(ctx.db, "initialized", True)
        ctx.db.execute(
            "UPDATE run_state SET status='RUNNING',updated_at=? WHERE status='INITIALIZING'",
            (utcnow(),),
        )
        budget.save()
        emit(ctx.db, "AXIOM_INIT", problem.model_dump(), actor_role="director")


def _draft(ctx, branch):
    return resolve_uri(ctx.root, branch["workspace_uri"] + "/notes.md")


async def _candidates(ctx, branch, role, items):
    prepared = []
    relevant = relevant_cards(ctx.db, branch)
    for item in items:
        extra = []
        for key in item.depends_on:
            row = ctx.db.execute("SELECT * FROM blackboard_cards WHERE id=?", (key,)).fetchone()
            if row is None:
                raise ValueError("Unknown dependency " + key)
            if item.tier == "L2" and row["tier"] != "L2":
                raise ValueError("Verified claims may only depend on verified premises")
            if not any(c["id"] == key for c in relevant):
                extra.append(decode_row(row))
        fields = await evaluate(ctx, branch["id"], item, role, relevant + extra)
        prepared.append((fields, item.depends_on, role))
    return prepared


async def _harvest(ctx, branch, reason):
    data = {
        "branch": branch,
        "reason": reason,
        "private_notes": _draft(ctx, branch).read_text(encoding="utf8")[-16000:],
        "scripts": [p.name for p in _draft(ctx, branch).parent.joinpath("scripts").glob("*")],
    }
    result = await ctx.ask(
        "harvester", data, HarvesterOutput, _draft(ctx, branch).parent, branch["id"]
    )
    return await _candidates(ctx, branch, "harvester", result.candidate_cards)


def _commit_cards(ctx, prepared):
    from .evidence import register_claim

    promoted = 0
    for fields, depends_on, role in prepared:
        prefix = {"L_NEG": "NEG-", "L1": "L1-", "L2": "L2-"}[fields["tier"]]
        card = BlackboardCard(id=_next(ctx.db, "blackboard_cards", prefix), **fields)
        edges = [
            DependencyEdge(card_id=card.id, depends_on_id=target)
            for target in dict.fromkeys(depends_on)
        ]
        if critic := card.verification_evidence.get("critic"):
            emit(ctx.db, "CRITIC_VERDICT", critic, card.source_branch_id, "critic")
        if card.tier == "L2":
            promote_card(ctx.root, ctx.db, card, edges)
            promoted += 1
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
            verification_rule_version="v1-legacy",
            validity_status=validity,
            task_namespace="main",
        )
    return promoted


async def _review(ctx, iteration, budget):
    db = ctx.db
    ctx.progress.check()
    ctx.progress.start("review")
    with TemporaryDirectory() as tmp:
        result = await ctx.ask(
            "director",
            {
                "step": "REVIEW",
                "problem": ctx.manifest.problem.model_dump(),
                "literature_leads": brief(db),
                **director_digest(db),
            },
            DirectorOutput,
            Path(tmp),
        )
    pruned = {}
    for bid in dict.fromkeys(result.prune):
        row = db.execute(
            "SELECT * FROM branches WHERE id=? AND status IN ('PENDING','HIBERNATED','BLOCKED')",
            (bid,),
        ).fetchone()
        if row:
            pruned[bid] = await _harvest(ctx, decode_row(row), "PRUNED")
    with transaction(db):
        clear_step(db)
        for bid, cards in pruned.items():
            _commit_cards(ctx, cards)
            db.execute(
                "UPDATE branches SET status='PRUNED',blocked_by_want_id=NULL,updated_at=? WHERE id=?",
                (utcnow(), bid),
            )
            for row in db.execute(
                "SELECT * FROM want_items WHERE status='OPEN' AND requester_branch_id=?", (bid,)
            ).fetchall():
                item = WantItem.model_validate(decode_row(row))
                item.status = "CLOSED"
                item.updated_at = utcnow()
                save_want(ctx.root, db, item)
            emit(db, "HARVESTED", {"reason": "PRUNED"}, bid, "harvester")
        for priority in result.priorities:
            db.execute(
                "UPDATE branches SET priority_score=? WHERE niche_tag=? AND status='PENDING'",
                (priority.priority_score, priority.niche_tag),
            )
        for proposal in result.branches:
            _spawn(ctx, proposal, proposal.parent_id)
        checkpoint(db, "reviewed", iteration)
        db.execute("UPDATE run_state SET stagnation_counter=0")
        emit(db, "DIRECTOR_REVIEW", result.model_dump(mode="json"), actor_role="director")
        if result.completed:
            budget.save()
            _finish(db, "COMPLETED", "director")
    return result.completed


def _finish(db, status, reason):
    checkpoint(db, "pause_reason", reason if status == "PAUSED" else None)
    db.execute(
        "UPDATE run_state SET status=?,updated_at=?,active_branch_ids_json='[]'", (status, utcnow())
    )
    emit(db, "RUN_" + status, {"reason": reason})


def _sync_active(db):
    active = [
        row[0] for row in db.execute("SELECT id FROM branches WHERE status='ACTIVE' ORDER BY id")
    ]
    db.execute(
        "UPDATE run_state SET active_branch_ids_json=?,updated_at=?", (json.dumps(active), utcnow())
    )


def _claim(ctx, branch):
    db = ctx.db
    bid = branch["id"]
    role = research_role(branch["epistemic_move"])
    pin = ctx.manifest.model_policy.for_role(role, bid)
    with transaction(db):
        ctx.progress.check()
        ctx.progress.start("branch", bid)
        # A resumed step may only need an organizer or critic. Its author
        # remains the one recorded with the saved report or answer.
        db.execute("UPDATE branches SET status='ACTIVE',updated_at=? WHERE id=?", (utcnow(), bid))
        _sync_active(db)
        emit(db, "STEP_STARTED", pin.model_dump(), bid, role)


async def _step(ctx, branch, budget):
    db = ctx.db
    bid = branch["id"]
    role = research_role(branch["epistemic_move"])
    ctx.progress.check()
    notes = _draft(ctx, branch)
    past = notes.read_text(encoding="utf8")
    parents = [
        dict(
            db.execute(
                "SELECT id,title,hypothesis,summary FROM branches WHERE id=?", (pid,)
            ).fetchone()
        )
        for pid in dict.fromkeys([branch["parent_id"], *branch["merged_from"]])
        if pid
    ]
    data = {
        "step": "EXPLORE",
        "problem": ctx.manifest.problem.model_dump(),
        "branch": branch,
        "previous_notes": past[-10000:],
        "parents": parents,
        "cards": relevant_cards(db, branch),
        "literature_leads": brief(db, branch, limit=3),
        "open_wants": [
            decode_row(r)
            for r in db.execute(
                "SELECT * FROM want_items WHERE status='OPEN' ORDER BY updated_at DESC LIMIT 12"
            )
        ],
    }
    # Keep the original inputs across a pause even when another branch has
    # meanwhile added verified cards, wants or references.
    data = ctx.progress.step.setdefault("input", data)
    ctx.progress.persist()
    # Writable L0 stays separate from immutable, content-addressed reproduction scripts.
    work = resolve_uri(ctx.root, branch["workspace_uri"] + "/draft")
    work.mkdir(exist_ok=True)
    for name in ("scripts", "outputs"):
        resolve_uri(ctx.root, branch["workspace_uri"] + "/draft/" + name).mkdir(exist_ok=True)
    output = await ctx.ask(role, data, ExplorerOutput, work, bid)
    summary = clean(output.summary_markdown, ctx.root, ctx.config)
    if not ctx.progress.step.get("notes_saved"):
        with transaction(db):
            stage_write(db, notes, (past + "\n\n" + summary).strip().encode())
            ctx.progress.step["notes_saved"] = True
            ctx.progress.persist()
    for item in output.candidate_cards:
        uri = item.repro_script_uri
        if (
            uri
            and uri.startswith(branch["workspace_uri"] + "/scripts/")
            and not ctx.progress.step.get("research")
        ):
            source = resolve_uri(ctx.root, uri.replace("/scripts/", "/draft/scripts/", 1))
            if source.is_file():
                from hashlib import sha256

                content = source.read_bytes()
                if source.suffix not in {".py", ".lean", ".smt2"}:
                    raise ValueError("Unsupported probe")
                item.repro_script_uri = (
                    branch["workspace_uri"]
                    + "/scripts/"
                    + sha256(content).hexdigest()
                    + source.suffix
                )
                atomic_write(resolve_uri(ctx.root, item.repro_script_uri), content)
    prepared = await _candidates(ctx, branch, role, output.candidate_cards)
    if output.outcome == "DEAD_END":
        prepared.extend(await _harvest(ctx, branch, "DEAD_END"))
    with transaction(db):
        if budget.failed:
            raise Drain("failed")
        clear_step(db, bid)
        promoted = _commit_cards(ctx, prepared)
        for proposal in output.child_branches:
            _spawn(ctx, proposal, bid)
        wants = []
        for proposal in output.want_items:
            want = WantItem(
                id=_next(db, "want_items", "WANT-"),
                requester_branch_id=bid,
                **proposal.model_dump(),
            )
            save_want(ctx.root, db, want)
            emit(db, "WANT_CREATED", {"want_id": want.id}, bid, role)
            wants.append(want.id)
        status = {
            "DEAD_END": "PRUNED",
            "BLOCKED_NEEDS_WANT": "HIBERNATED",
            "CONTINUE": "PENDING",
            "SPAWN_CHILDREN": "SOLVED",
            "SUBMIT_CANDIDATE": "VERIFIED" if promoted else "SOLVED",
        }[output.outcome]
        if output.outcome == "DEAD_END":
            emit(db, "HARVESTED", {"reason": "DEAD_END"}, bid, "harvester")
        author = ctx.result_pins[role]
        db.execute(
            """UPDATE branches SET status=?, summary=?, updated_at=?,blocked_by_want_id=?,
                    provenance_backend=?,provenance_model=?,
                    ucb_value=(ucb_visits*ucb_value+?)/(ucb_visits+1),ucb_visits=ucb_visits+1 WHERE id=?""",
            (
                status,
                summary,
                utcnow(),
                wants[0] if status == "HIBERNATED" else None,
                author.backend,
                author.model,
                float(bool(promoted)),
                bid,
            ),
        )
        db.execute(
            """UPDATE run_state SET iteration=iteration+1, updated_at=?,
               stagnation_counter=CASE WHEN ? THEN 0 ELSE stagnation_counter+1 END""",
            (utcnow(), bool(promoted)),
        )
        _sync_active(db)
        budget.save()
        emit(
            db, "STEP_COMMITTED", {"status": status, "iteration": state(db)["iteration"]}, bid, role
        )


async def _explore(ctx, budget, wakeup: asyncio.Event):
    """Refill on branch completion or a capacity change. All SQL commits stay on this loop."""
    db = ctx.db
    pending_limit = ctx.manifest.execution.max_iterations
    tasks = {}

    async def worker(child, branch):
        try:
            await _step(child, branch, budget)
        except Drain as exc:
            if not budget.failed and not budget.stop_reason:
                budget.stop_reason = str(exc)
            if not budget.failed:
                with transaction(db):
                    db.execute(
                        "UPDATE branches SET status='PENDING',updated_at=? WHERE id=? AND status='ACTIVE'",
                        (utcnow(), branch["id"]),
                    )
                    db.execute("UPDATE run_state SET status='PAUSING' WHERE status='RUNNING'")
                    _sync_active(db)
                    emit(db, "BRANCH_SAVED", {"reason": str(exc)}, branch["id"])
        except Exception as exc:  # noqa: BLE001 - record the first failure before any other writer runs
            if not budget.failed:
                budget.failed = True
                halt(child, exc, budget, branch["id"])
                for task in tasks:
                    if task is not asyncio.current_task() and not task.done():
                        task.cancel()

    try:
        while True:
            if budget.failed:
                return
            ctx.progress.check()
            current = state(db)
            n = current["iteration"]
            pending = get_checkpoint(db, "inflight")
            if not tasks and pending:
                if pending["kind"] == "review":
                    if await _review(ctx, n, budget):
                        return
                    continue
                if pending["kind"] == "literature":
                    await survey_if_due(ctx, budget)
                    continue
            _wake(ctx)
            saved = [
                row[0].split(":", 1)[1]
                for row in db.execute(
                    "SELECT key FROM checkpoints WHERE key GLOB 'inflight:*' ORDER BY key"
                )
                if row[0].split(":", 1)[1] not in tasks.values()
            ]
            if not tasks and not saved:
                await survey_if_due(ctx, budget)
                ctx.progress.check()
            # Reserve explicit iteration limits. Reviews wait for the current
            # writers, without stalling a fast lineage ahead of the boundary.
            wakeup.clear()
            capacity = ctx.config.tools.max_parallel_workers
            slots = capacity
            if pending_limit is not None:
                slots = min(slots, pending_limit - n)
            reviewed = get_checkpoint(db, "reviewed")
            due = (
                n // 5 > (reviewed or 0) // 5 or current["stagnation_counter"] >= 4
            ) and reviewed != n
            if not tasks and not saved and (due or not select_branch(db)):
                if get_checkpoint(db, "reviewed") != n:
                    if await _review(ctx, n, budget):
                        return
                    continue
                with transaction(db):
                    budget.save()
                    _finish(db, "PAUSED", "no_pending_branches")
                return
            if due and not saved:
                slots = 0
            if saved:
                # Restore interrupted work before admitting any new branch.
                slots = min(
                    capacity,
                    len(tasks) + len(saved),
                    pending_limit - n if pending_limit is not None else capacity,
                )
            while len(tasks) < slots and not wakeup.is_set():
                if saved:
                    row = db.execute(
                        "SELECT * FROM branches WHERE id=? AND status='PENDING'", (saved.pop(0),)
                    ).fetchone()
                    if not row:
                        raise ValueError("Missing pending branch checkpoint")
                    branch = decode_row(row)
                else:
                    branch = select_branch(db)
                    if not branch:
                        break
                child = replace(ctx, progress=None)
                child.progress = Progress(child, budget, branch["id"])
                _claim(child, branch)
                task = asyncio.create_task(worker(child, branch), name="research-" + branch["id"])
                tasks[task] = branch["id"]
                task.add_done_callback(lambda _: wakeup.set())
                # Let the worker check its gate before filling another slot.
                await asyncio.sleep(0)
                if any(t.done() for t in tasks) or budget.failed or budget.stop_reason:
                    break
            if not tasks:
                raise RuntimeError("Scheduler found no eligible work")
            await wakeup.wait()
            for task in list(tasks):
                if not task.done():
                    continue
                del tasks[task]
                if not task.cancelled():
                    task.result()
    except Drain as pause:
        # Already dispatched work may finish, but no further calls are admitted.
        budget.stop_reason = budget.stop_reason or str(pause)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if not budget.failed:
            ctx.progress.pause(budget.stop_reason)
    finally:
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def budget_completed(db):
    """Recognize the terminal marker written by older releases."""
    row = db.execute(
        "SELECT payload_json FROM events WHERE event_type='RUN_COMPLETED' ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    return bool(row and json.loads(row[0]).get("reason") == "budget")


def request_pause(root):
    with closing(connect(root)) as db, transaction(db):
        changed = db.execute(
            "UPDATE run_state SET status='PAUSING',updated_at=? WHERE status IN ('RUNNING','INITIALIZING')",
            (utcnow(),),
        )
        if changed.rowcount:
            emit(db, "PAUSE_REQUESTED")
        return state(db)


class Runner:
    def __init__(self, root: Path, backend=None, config=None):
        self.root = Path(root).resolve()
        self.backend = backend
        self.config = config or load_config()
        self._wakeup: asyncio.Event | None = None
        self.active_context: Context | None = None
        self.active_coordinator = None

    def set_parallel_workers(self, count: int):
        """Called on the runner's event loop. Leave in-flight branches untouched."""
        if count != self.config.tools.max_parallel_workers:
            self.config.tools.max_parallel_workers = count
            if self.active_coordinator is not None:
                self.active_coordinator.update_capacity(count)
            if self._wakeup is not None:
                self._wakeup.set()

    def cancel_task(self, task_id: str) -> bool:
        if self.active_coordinator is not None:
            return self.active_coordinator.cancel_task(task_id)
        with closing(connect(self.root)) as db, transaction(db):
            cur = db.execute(
                """UPDATE tasks SET status='CANCELLED', updated_at=?
                   WHERE task_id=? AND status IN ('READY','WAITING','LEASED','RUNNING','CANCEL_REQUESTED')""",
                (utcnow(), task_id),
            )
            emit(db, "TASK_CANCELLED", {"task_id": task_id})
            return bool(cur.rowcount)

    def pause_scope(self, scope_id: str, reason: str = "manual") -> dict:
        from .scopes import pause_scope as _pause_scope

        if self.active_coordinator is not None:
            return self.active_coordinator.pause_scope_by_id(scope_id, reason)
        with closing(connect(self.root)) as db, transaction(db):
            return _pause_scope(db, scope_id, reason)

    def resume_scope(self, scope_id: str) -> dict:
        from .scopes import resume_scope as _resume_scope

        if self.active_coordinator is not None:
            return self.active_coordinator.resume_scope_by_id(scope_id)
        with closing(connect(self.root)) as db, transaction(db):
            return _resume_scope(db, scope_id)

    @contextmanager
    def session(self):
        with FileLock(resolve_uri(self.root, "capsule://.lock"), timeout=0):
            manifest = sync_capsule(self.root)
            with closing(connect(self.root)) as db:
                self.active_context = Context(self.root, db, manifest, self.config, self.backend)
                try:
                    yield self.active_context
                finally:
                    self.active_context = None

    def pause(self):
        return request_pause(self.root)

    async def resume(self):
        return await self.run(resume=True)

    async def run(self, *, resume=False):
        with self.session() as ctx:
            db = ctx.db
            initial = state(db)["status"]
            if initial in {"PAUSED_ON_ERROR", "PAUSED"} and not resume:
                raise ValueError("An explicit resume is required")
            if initial == "COMPLETED" and not (resume and budget_completed(db)):
                return state(db)
            budget = Budget(ctx)
            try:
                if resume and (previous := get_checkpoint(db, "manuscript_pending")):
                    await self._paper(ctx, previous)
                    return state(db)
                ctx.progress = Progress(ctx, budget)
                with transaction(db):
                    from ..storage.migrations import ensure_v2_bootstrap

                    ensure_v2_bootstrap(db, self.root)
                    verify_policy(ctx)
                    migrate_branch(db)
                    if not get_checkpoint(db, "inflight"):
                        db.execute("DELETE FROM checkpoints WHERE key='next_action'")
                    checkpoint(db, "pause_reason", None)
                    db.execute(
                        "UPDATE branches SET status='PENDING',updated_at=? WHERE status IN ('ACTIVE','INTERRUPTED')",
                        (utcnow(),),
                    )
                    initialized = get_checkpoint(db, "initialized", False)
                    db.execute(
                        """UPDATE run_state SET status=?,started_at=COALESCE(started_at,?),updated_at=?,
                        active_branch_ids_json='[]',last_error_backend=NULL,last_error_model=NULL,
                        last_error_message=NULL,last_error_code=NULL""",
                        ("RUNNING" if initialized else "INITIALIZING", utcnow(), utcnow()),
                    )
                    emit(db, "RUN_RESUMED" if resume else "RUN_STARTED")
                mode = ctx.manifest.execution.architecture.mode
                if mode in ("v2_hierarchical", "v2_planner"):
                    from .v2_orchestrator import run_v2

                    return await run_v2(self, ctx, budget, resume=resume)
                if not initialized:
                    await survey_if_due(ctx, budget)
                    await _initialize(ctx, budget)
                self._wakeup = asyncio.Event()
                await _explore(ctx, budget, self._wakeup)
            except Drain as pause:
                ctx.progress.pause(str(pause))
            except asyncio.CancelledError:
                # _explore has joined its workers and the CLI adapters have stopped their children.
                if ctx.progress and state(db)["status"] == "PAUSING":
                    ctx.progress.pause("interrupted")
                raise
            except Exception as exc:  # noqa: BLE001 - last boundary before a durable halt
                halt(ctx, exc, budget)
            finally:
                self._wakeup = None
            return state(db)

    async def manuscript(self):
        with self.session() as ctx:
            if get_checkpoint(ctx.db, "manuscript_pending"):
                raise ValueError("请从检查点继续已有的论文写作任务。")
            if state(ctx.db)["status"] == "PAUSED_ON_ERROR":
                raise ValueError("Resume the halted run first")
            try:
                return await self._paper(ctx, state(ctx.db)["status"])
            except Exception as exc:  # noqa: BLE001 - same checkpoint contract for papers
                halt(ctx, exc)
                return state(ctx.db)

    async def _paper(self, ctx, previous):
        from .manuscript import write_manuscript

        ctx.role = "manuscript"
        with transaction(ctx.db):
            verify_policy(ctx)
            if not get_checkpoint(ctx.db, "manuscript_pending"):
                checkpoint(ctx.db, "before_paper_reason", get_checkpoint(ctx.db, "pause_reason"))
            checkpoint(ctx.db, "manuscript_pending", previous)
            emit(ctx.db, "MANUSCRIPT_STARTED", actor_role="manuscript")
        try:
            result = await write_manuscript(ctx)
        except Drain as pause:
            with transaction(ctx.db):
                _finish(ctx.db, "PAUSED", str(pause))
            return state(ctx.db)
        with transaction(ctx.db):
            checkpoint(ctx.db, "manuscript_pending", None)
            checkpoint(ctx.db, "pause_reason", get_checkpoint(ctx.db, "before_paper_reason"))
            ctx.db.execute(
                """UPDATE run_state SET status=?,updated_at=?,last_error_code=NULL,
                            last_error_message=NULL,last_error_backend=NULL,last_error_model=NULL""",
                (previous, utcnow()),
            )
            emit(ctx.db, "MANUSCRIPT_READY", result, actor_role="manuscript")
        return result
