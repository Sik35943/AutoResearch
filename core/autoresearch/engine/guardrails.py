"""Durable pin, watchdog and halt records. No model selection happens on failure."""

import json
import os
import re
from time import monotonic

from ..backends.base import BackendError, BackendErrorKind
from ..storage.capsule import portable_text
from ..storage.db import emit, transaction, utcnow
from ..tools.exa_credentials import resolve_exa_credential


def get_checkpoint(db, key, default=None):
    row = db.execute("SELECT value FROM checkpoints WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def checkpoint(db, key, value):
    db.execute("INSERT OR REPLACE INTO checkpoints VALUES(?,?)", (key, json.dumps(value)))


def get_policy_version(db) -> int:
    return int(get_checkpoint(db, "policy_version", 1))


def bump_policy_version(db) -> int:
    version = get_policy_version(db) + 1
    checkpoint(db, "policy_version", version)
    return version


def get_run_epoch(db) -> int:
    return int(get_checkpoint(db, "run_epoch", 0))


def bump_run_epoch(db) -> int:
    epoch = get_run_epoch(db) + 1
    checkpoint(db, "run_epoch", epoch)
    return epoch


def verify_policy(ctx):
    policy = ctx.manifest.model_policy
    saved = get_checkpoint(ctx.db, "policy")
    current = policy.model_dump(mode="json")
    if saved is not None:
        # Older checkpoints predate literature, scope_lead and branch-specific pins.
        saved["role_overrides"].setdefault("literature", None)
        saved["role_overrides"].setdefault("scope_lead", None)
        saved.setdefault("branch_overrides", {})
    if saved is not None and saved != current:
        pin = saved["default"]
        raise BackendError(
            BackendErrorKind.MODEL_UNAVAILABLE,
            "Model policy changed. Restore the checkpoint pins before resuming.",
            pin["backend"],
            pin["model"],
        )
    checkpoint(ctx.db, "policy", current)


def clean(text, root, config):
    for key in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "AGY_API_KEY",
        config.backends.http_api.api_key_env,
    ):
        if secret := os.getenv(key):
            text = text.replace(secret, "[redacted]")
    if secret := resolve_exa_credential(config.tools.exa_api_key_env).key:
        text = text.replace(secret, "[redacted]")
    return portable_text(re.sub(r"(?i)bearer\s+[^\s'\"]+", "Bearer [redacted]", text), root)


class Budget:
    def __init__(self, ctx):
        self.ctx = ctx
        self.elapsed = get_checkpoint(ctx.db, "elapsed", 0.0)
        self.start = monotonic()
        self.stop_reason = None
        self.failed = False

    def save(self):
        checkpoint(self.ctx.db, "elapsed", self.used())

    def used(self):
        return self.elapsed + monotonic() - self.start

    def limit(self, iteration):
        limits = self.ctx.manifest.execution
        if limits.max_iterations is not None and iteration >= limits.max_iterations:
            return "iterations"
        if limits.max_wall_hours is not None and self.used() >= limits.max_wall_hours * 3600:
            return "time"
        return None


def halt(ctx, exc, budget=None, branch_id=None):
    db = ctx.db
    spec = getattr(ctx, "invocation_pin", None) or ctx.manifest.model_policy.for_role(
        ctx.role, branch_id
    )
    if not isinstance(exc, BackendError):
        kind = (
            BackendErrorKind.TIMEOUT
            if isinstance(exc, TimeoutError)
            else BackendErrorKind.SUBPROCESS_FAILED
        )
        exc = BackendError(kind, str(exc) or type(exc).__name__, spec.backend, spec.model)
    message = clean(str(exc), ctx.root, ctx.config)
    payload = {
        "kind": exc.kind.value,
        "message": message,
        "backend": exc.backend,
        "model": exc.model,
        "reasoning_effort": spec.reasoning_effort,
        "exit_code": exc.exit_code,
        "stderr": clean(exc.stderr, ctx.root, ctx.config)[-4096:],
    }
    with transaction(db):
        if budget:
            budget.save()
        if branch_id:
            checkpoint(
                db,
                "next_action",
                get_checkpoint(
                    db, "next_action:" + branch_id, {"role": ctx.role, "branch_id": branch_id}
                ),
            )
        db.execute(
            "UPDATE branches SET status='INTERRUPTED', updated_at=? WHERE status='ACTIVE'",
            (utcnow(),),
        )
        db.execute(
            """UPDATE run_state SET status='PAUSED_ON_ERROR', updated_at=?,
          last_error_code=?,last_error_message=?,last_error_backend=?,last_error_model=?,
          active_branch_ids_json='[]'""",
            (utcnow(), exc.kind.value, message, exc.backend, exc.model),
        )
        emit(db, "RUN_HALTED_ON_ERROR", payload, branch_id, ctx.role)
