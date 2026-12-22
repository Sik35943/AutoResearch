"""Private, short-lived step checkpoints. No partial answer is a Blackboard asset."""

import hashlib
import json

from ..backends.agy_cli import AgyCLI
from ..backends.agy_quota import agy_remaining
from ..backends.codex_cli import CodexCLI
from ..backends.codex_models import remaining_quota
from ..storage.db import emit, state, transaction, utcnow
from .guardrails import checkpoint, get_checkpoint


class Drain(Exception):
    """The next dispatch was declined. All previous calls have returned."""


class PinChanged(Exception):
    """A manual switch superseded a quota check before the first dispatch."""


async def subscription_remaining(cfg, spec):
    if spec.backend == "agy_cli":
        return await agy_remaining(AgyCLI(**cfg.model_dump()), spec.model)
    return await remaining_quota(CodexCLI(**cfg.model_dump()))


def clear_step(db, branch_id=None):
    suffix = ":" + branch_id if branch_id else ""
    db.execute(
        "DELETE FROM checkpoints WHERE key IN (?,?)", ("inflight" + suffix, "next_action" + suffix)
    )


def migrate_branch(db):
    """Move a pre-parallel checkpoint into its owning branch's namespace."""
    old = get_checkpoint(db, "inflight")
    if old and old["kind"] == "branch":
        bid = old["branch_id"]
        checkpoint(db, "inflight:" + bid, old)
        if action := get_checkpoint(db, "next_action"):
            checkpoint(db, "next_action:" + bid, action)
        clear_step(db)


def branch_actions(db):
    return [
        json.loads(row[0])
        for row in db.execute(
            "SELECT value FROM checkpoints WHERE key GLOB 'next_action:*' ORDER BY key"
        )
    ]


class Progress:
    def __init__(self, ctx, budget, branch_id=None):
        self.ctx = ctx
        self.db = ctx.db
        self.budget = budget
        self.suffix = ":" + branch_id if branch_id else ""
        self.key = "inflight" + self.suffix
        self.step = get_checkpoint(self.db, self.key)
        self.index = 0

    def start(self, kind, branch_id=None):
        self.index = 0
        self.step = get_checkpoint(self.db, self.key)
        if self.step and (self.step["kind"], self.step["branch_id"]) == (kind, branch_id):
            return
        self.step = {"kind": kind, "branch_id": branch_id, "calls": []}
        self.persist()

    def persist(self):
        checkpoint(self.db, self.key, self.step)

    def check(self, action=None, branch_id=None):
        # A separately requested paper shares the quota gate, never the
        # research step's counters or private continuation.
        if self.budget is None:
            return
        if action:
            checkpoint(
                self.db, "next_action" + self.suffix, {"role": action, "branch_id": branch_id}
            )
        if self.budget.failed or self.budget.stop_reason:
            raise Drain(self.budget.stop_reason or "failed")
        current = state(self.db)
        if current["status"] == "PAUSING":
            raise Drain("requested")
        if reason := self.budget.limit(current["iteration"]):
            raise Drain(reason)

    async def admit(self, role, branch_id, spec, task="", briefs=None, *, continuation=False):
        self.check(role, branch_id)
        execution = self.ctx.manifest.execution
        threshold = {
            "codex_cli": execution.codex_reserve_percent,
            "agy_cli": execution.agy_reserve_percent,
        }.get(spec.backend, 0)
        cfg = getattr(self.ctx.config.backends, spec.backend)
        if threshold and cfg.auth_mode == "subscription":
            remaining = await subscription_remaining(cfg, spec)
            self.check()
            # Only a call already sent to the backend owns its later tool rounds.
            if (
                not continuation
                and self.ctx.manifest.model_policy.for_role(self.ctx.role, branch_id) != spec
            ):
                raise PinChanged
            with transaction(self.db):
                checkpoint(self.db, "quota_remaining", remaining)
                checkpoint(self.db, "quota_backend", spec.backend)
                emit(
                    self.db,
                    "QUOTA_CHECKED",
                    {
                        "backend": spec.backend,
                        "model": spec.model,
                        "remaining": remaining,
                        "reserve": threshold,
                    },
                    branch_id,
                    role,
                )
            if remaining is None:
                raise Drain("quota_unknown")
            if remaining <= threshold:
                raise Drain("quota_reserve")
        # Serialize admission against pause requests from another process.
        with transaction(self.db):
            self.check()
            return emit(
                self.db,
                "AGENT_STARTED",
                {**spec.model_dump(), "task": task, "briefs": briefs or []},
                branch_id,
                role,
            )

    def call(self, role, branch_id, schema, data):
        # Workspaces, generated timestamps and prior draft appends can differ
        # after reopening. Critic input includes the complete fresh evidence.
        if role in ("explorer", "synthesizer"):
            data = {**data, "branch": branch_id, "previous_notes": None}
        raw = json.dumps(
            [role, branch_id, schema.__name__, data], sort_keys=True, ensure_ascii=False
        )
        signature = hashlib.sha256(raw.encode()).hexdigest()
        calls = self.step["calls"]
        i = self.index
        self.index += 1
        if i < len(calls) and calls[i]["signature"] == signature:
            return calls[i]
        del calls[i:]
        record = {"signature": signature, "history": []}
        calls.append(record)
        return record

    def record_author(self, role, branch_id, record):
        if role in {"explorer", "synthesizer"} and (pin := record.get("pin")):
            self.db.execute(
                "UPDATE branches SET provenance_backend=?,provenance_model=? WHERE id=?",
                (pin["backend"], pin["model"], branch_id),
            )

    def save(self, role, branch_id, record):
        with transaction(self.db):
            self.record_author(role, branch_id, record)
            self.persist()
            self.budget.save()
            emit(self.db, "AGENT_CHECKPOINT", {"complete": "answer" in record}, branch_id, role)

    def pause(self, reason):
        with transaction(self.db):
            self.budget.save()
            self.db.execute(
                "UPDATE branches SET status='PENDING',updated_at=? WHERE status='ACTIVE'",
                (utcnow(),),
            )
            self.db.execute(
                "UPDATE run_state SET status='PAUSED',updated_at=?,active_branch_ids_json='[]'",
                (utcnow(),),
            )
            checkpoint(self.db, "pause_reason", reason)
            actions = branch_actions(self.db)
            if actions:
                checkpoint(self.db, "next_action", actions[0])
            emit(
                self.db,
                "RUN_PAUSED",
                {"reason": reason, "next": get_checkpoint(self.db, "next_action")},
            )
