"""Reliable inbox delivery, idempotent author submissions, action commit guards, and T0-T4 metrics (§12-13, V01-V04, V09)."""

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from ..models.v2 import SubmissionEnvelope
from ..storage.db import decode_row, emit, utcnow
from ..storage.migrations import GLOBAL_SCOPE_ID
from .evidence import check_claim_usable, get_claim, open_challenge
from .guardrails import get_policy_version, get_run_epoch
from .resources import MachineLedger, reserve_project_ticket
from .scopes import get_scope, resolve_live_recipient
from .verification import enqueue_verification


def _content_hash(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf8")).hexdigest()


def enqueue_inbox(
    db: sqlite3.Connection,
    scope_id: str,
    event_id: int,
    kind: str,
    priority: str,
    payload: dict,
    *,
    causation_id: int | None = None,
    t0_ready_at: str | None = None,
    guard_applied_at: str | None = None,
) -> int | None:
    """Idempotently enqueue an event into a scope's persistent inbox (UNIQUE(scope_id, event_id))."""
    if priority not in ("CRITICAL", "HIGH", "NORMAL", "LOW"):
        priority = "NORMAL"
    target = scope_id
    if get_scope(db, target) is None:
        target = resolve_live_recipient(db, scope_id) or GLOBAL_SCOPE_ID
    now = utcnow()
    cur = db.execute(
        """INSERT OR IGNORE INTO inbox_items(
            scope_id, event_id, causation_id, kind, priority, status,
            t0_ready_at, t1_recorded_at, t2_visible_at, guard_applied_at,
            payload_json, created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?)""",
        (
            target,
            int(event_id),
            causation_id,
            kind,
            priority,
            t0_ready_at,  # NEVER fabricate t0 = t1 when backend lacks T0 (§13.2)!
            now,
            now,
            guard_applied_at,
            json.dumps(payload, ensure_ascii=False),
            now,
            now,
        ),
    )
    return cur.lastrowid if cur.rowcount else None


def read_inbox(
    db: sqlite3.Connection,
    scope_id: str,
    owner_epoch: int,
    limit: int = 16,
) -> list[dict]:
    """Read PENDING and unhandled READ items for scope_id, advancing PENDING -> READ only for owner_epoch."""
    scope = get_scope(db, scope_id)
    if scope is None:
        raise ValueError(f"Unknown scope: {scope_id}")
    if int(scope["owner_epoch"]) != int(owner_epoch):
        raise PermissionError(
            f"Stale owner_epoch {owner_epoch} for scope {scope_id} (current={scope['owner_epoch']})"
        )
    rows = [
        decode_row(r)
        for r in db.execute(
            """SELECT * FROM inbox_items
               WHERE scope_id=? AND status IN ('PENDING','READ')
               ORDER BY CASE priority
                   WHEN 'CRITICAL' THEN 0
                   WHEN 'HIGH' THEN 1
                   WHEN 'NORMAL' THEN 2
                   ELSE 3
               END, id ASC
               LIMIT ?""",
            (scope_id, limit),
        )
    ]
    now = utcnow()
    for row in rows:
        if row["status"] == "PENDING":
            db.execute(
                """UPDATE inbox_items
                   SET status='READ', owner_epoch_read=?, updated_at=?
                   WHERE id=? AND status='PENDING'""",
                (int(owner_epoch), now, row["id"]),
            )
            row["status"] = "READ"
            row["owner_epoch_read"] = int(owner_epoch)
    return rows


def ack_inbox(
    db: sqlite3.Connection,
    scope_id: str,
    owner_epoch: int,
    event_ids: list[int],
    decision_id: str,
    reason: str = "",
    *,
    t4_effective_at: str | None = None,
) -> int:
    """Mark specific events HANDLED ONLY if caller holds current owner_epoch (V03)."""
    scope = get_scope(db, scope_id)
    if scope is None:
        raise ValueError(f"Unknown scope: {scope_id}")
    if int(scope["owner_epoch"]) != int(owner_epoch):
        raise PermissionError(
            f"Stale owner_epoch {owner_epoch} cannot ack inbox for scope {scope_id} "
            f"(current={scope['owner_epoch']})"
        )
    if not event_ids:
        return 0
    now = utcnow()
    eff = t4_effective_at or now
    placeholders = ",".join("?" for _ in event_ids)
    cur = db.execute(
        f"""UPDATE inbox_items
            SET status='HANDLED', owner_epoch_handled=?, handled_decision_id=?,
                handled_reason=?, t3_handled_at=COALESCE(t3_handled_at, ?),
                t4_effective_at=COALESCE(t4_effective_at, ?), updated_at=?
            WHERE scope_id=? AND event_id IN ({placeholders}) AND status IN ('PENDING','READ')""",
        (int(owner_epoch), decision_id, reason, now, eff, now, scope_id, *event_ids),
    )
    return cur.rowcount


def accept_report(root: Path, db: sqlite3.Connection, envelope: SubmissionEnvelope) -> dict:
    """Atomically accept an early/final/correction submission with exact §13.4 semantics (V01-V02)."""
    now = utcnow()
    body_dict = envelope.body.model_dump(mode="json")
    canonical = {
        "attempt_id": envelope.attempt_id,
        "submission_id": envelope.submission_id,
        "stage": envelope.stage,
        "finding_id": envelope.finding_id,
        "revision": envelope.revision,
        "body": body_dict,
    }
    digest = _content_hash(canonical)

    # 1. Deduplication & conflict isolation on (attempt_id, submission_id).
    existing = db.execute(
        "SELECT * FROM submissions WHERE attempt_id=? AND submission_id=?",
        (envelope.attempt_id, envelope.submission_id),
    ).fetchone()
    if existing:
        row = decode_row(existing)
        if row["content_hash"] == digest:
            return {
                "receipt_id": row["receipt_id"],
                "deduplicated": True,
                "conflict": False,
                "is_late": bool(row["is_late"]),
            }
        # Same submission_id, DIFFERENT content -> isolate conflict without executing second actions.
        db.execute(
            """UPDATE submissions SET conflict_flag=1, conflict_payload_json=?
               WHERE receipt_id=?""",
            (json.dumps(canonical, ensure_ascii=False), row["receipt_id"]),
        )
        emit(
            db,
            "SUBMISSION_CONFLICT",
            {
                "attempt_id": envelope.attempt_id,
                "submission_id": envelope.submission_id,
                "receipt_id": row["receipt_id"],
                "existing_hash": row["content_hash"],
                "incoming_hash": digest,
            },
            envelope.branch_id,
        )
        return {
            "receipt_id": row["receipt_id"],
            "deduplicated": False,
            "conflict": True,
            "is_late": False,
        }

    # 2. Check attempt lease & task status for late returns.
    attempt_row = db.execute(
        "SELECT * FROM attempts WHERE attempt_id=?", (envelope.attempt_id,)
    ).fetchone()
    attempt = decode_row(attempt_row) if attempt_row else None
    is_late = False
    task_id = envelope.task_id or (attempt["task_id"] if attempt else None)
    scope_id = envelope.scope_id
    branch_id = envelope.branch_id
    replicate_id = envelope.replicate_id or (attempt["replicate_id"] if attempt else "rep-1")
    if attempt:
        if int(attempt["lease_epoch"]) != int(envelope.lease_epoch):
            is_late = True
        if attempt["status"] in ("CANCELLED", "CANCEL_REQUESTED"):
            is_late = True
    if task_id:
        t_row = db.execute("SELECT owner_scope_id, branch_id, status FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if t_row:
            scope_id = scope_id or t_row["owner_scope_id"]
            branch_id = branch_id or t_row["branch_id"]
            if t_row["status"] in ("CANCELLED", "CANCEL_REQUESTED"):
                is_late = True
    scope_id = resolve_live_recipient(db, scope_id or GLOBAL_SCOPE_ID) or GLOBAL_SCOPE_ID

    # Enforce single final receipt per attempt (non-conflicting).
    if envelope.stage == "final" and not is_late:
        prior_final = db.execute(
            "SELECT receipt_id, content_hash FROM submissions WHERE attempt_id=? AND stage='final' AND conflict_flag=0",
            (envelope.attempt_id,),
        ).fetchone()
        if prior_final:
            # Treat duplicate final with same content as idempotent; different content as conflict.
            if prior_final["content_hash"] == digest:
                return {
                    "receipt_id": prior_final["receipt_id"],
                    "deduplicated": True,
                    "conflict": False,
                    "is_late": False,
                }
            receipt_id = f"RCP-{uuid4().hex[:10]}"
            db.execute(
                """INSERT INTO submissions(
                    receipt_id, attempt_id, submission_id, stage, content_hash,
                    payload_json, conflict_flag, is_late, created_at
                ) VALUES(?, ?, ?, ?, ?, ?, 1, 0, ?)""",
                (
                    receipt_id,
                    envelope.attempt_id,
                    envelope.submission_id,
                    envelope.stage,
                    digest,
                    json.dumps(canonical, ensure_ascii=False),
                    now,
                ),
            )
            emit(
                db,
                "SUBMISSION_CONFLICT",
                {"attempt_id": envelope.attempt_id, "submission_id": envelope.submission_id, "reason": "duplicate_final"},
                branch_id,
            )
            return {"receipt_id": receipt_id, "deduplicated": False, "conflict": True, "is_late": False}

    receipt_id = f"RCP-{uuid4().hex[:10]}"
    db.execute(
        """INSERT INTO submissions(
            receipt_id, attempt_id, submission_id, stage, content_hash,
            payload_json, conflict_flag, is_late, created_at
        ) VALUES(?, ?, ?, ?, ?, ?, 0, ?, ?)""",
        (
            receipt_id,
            envelope.attempt_id,
            envelope.submission_id,
            envelope.stage,
            digest,
            json.dumps(canonical, ensure_ascii=False),
            int(is_late),
            now,
        ),
    )

    # Late result: archive and notify current live scope WITHOUT mutating active task/attempt.
    if is_late:
        seq = emit(
            db,
            "LATE_REPORT_RECEIVED",
            {
                "receipt_id": receipt_id,
                "attempt_id": envelope.attempt_id,
                "task_id": task_id,
                "finding_id": envelope.finding_id,
                "stage": envelope.stage,
            },
            branch_id,
        )
        enqueue_inbox(
            db,
            scope_id,
            seq,
            "LATE_REPORT_RECEIVED",
            "NORMAL",
            {"receipt_id": receipt_id, "attempt_id": envelope.attempt_id, "finding_id": envelope.finding_id},
            t0_ready_at=envelope.t0_ready_at,
        )
        return {"receipt_id": receipt_id, "deduplicated": False, "conflict": False, "is_late": True}

    # 3. Record finding revision (preserve earliest T0 if already known, never fabricate T0=T1).
    guard_applied_at = None
    challenge_ids = []
    for chg in envelope.body.challenges:
        if get_claim(db, chg.claim_id, chg.claim_revision) is not None:
            opened = open_challenge(
                db,
                chg.claim_id,
                chg.claim_revision,
                chg.challenger_ref or envelope.finding_id,
                chg.quantifier_target,
                chg.witness,
                chg.severity,
            )
            challenge_ids.append(opened["challenge_id"])
            if chg.severity == "CRITICAL" and guard_applied_at is None:
                guard_applied_at = opened["guard_applied_at"]

    db.execute(
        """INSERT INTO findings(
            finding_id, revision, attempt_id, task_id, scope_id, task_outcome,
            question, observed_json, interpretation, scope_conditions_json,
            artifacts_json, candidate_claims_json, unresolved_json, reopen_when_json,
            suggested_action, t0_ready_at, t1_recorded_at, t2_visible_at, guard_applied_at, created_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(finding_id, revision) DO UPDATE SET
            observed_json=excluded.observed_json,
            interpretation=excluded.interpretation,
            artifacts_json=excluded.artifacts_json,
            unresolved_json=excluded.unresolved_json,
            reopen_when_json=excluded.reopen_when_json,
            suggested_action=excluded.suggested_action,
            t0_ready_at=COALESCE(findings.t0_ready_at, excluded.t0_ready_at),
            guard_applied_at=COALESCE(findings.guard_applied_at, excluded.guard_applied_at)""",
        (
            envelope.finding_id,
            int(envelope.revision),
            envelope.attempt_id,
            task_id,
            scope_id,
            envelope.body.task_outcome,
            envelope.body.question,
            json.dumps(envelope.body.observed, ensure_ascii=False),
            envelope.body.interpretation,
            json.dumps(envelope.body.scope, ensure_ascii=False),
            json.dumps(envelope.body.artifacts, ensure_ascii=False),
            json.dumps(envelope.body.candidate_claims, ensure_ascii=False),
            json.dumps(envelope.body.unresolved, ensure_ascii=False),
            json.dumps(envelope.body.reopen_when, ensure_ascii=False),
            envelope.body.suggested_action,
            envelope.t0_ready_at,
            now,
            now,
            guard_applied_at,
            now,
        ),
    )

    # 4. Record structured failure memory when outcome is non-supported.
    if envelope.body.task_outcome in ("refuted", "inconclusive", "engineering_failed", "blocked"):
        cat = {
            "refuted": "counterexample",
            "inconclusive": "inconclusive",
            "engineering_failed": "engineering_failed",
            "blocked": "inconclusive",
        }[envelope.body.task_outcome]
        db.execute(
            """INSERT INTO failure_records(
                id, task_id, attempt_id, scope_id, category, problem_norm,
                premises_json, env_fingerprint, method, stop_condition,
                witness_json, reopen_when_json, created_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, '', '', '', ?, ?, ?)""",
            (
                f"FAIL-{uuid4().hex[:10]}",
                task_id,
                envelope.attempt_id,
                scope_id,
                cat,
                " ".join(envelope.body.question.casefold().split())[:200],
                json.dumps(envelope.body.scope, ensure_ascii=False),
                json.dumps(envelope.body.observed, ensure_ascii=False),
                json.dumps(envelope.body.reopen_when, ensure_ascii=False),
                now,
            ),
        )

    # 5. Enqueue deduplicated verification job (V01: early+final share key; V02: distinct replicates stay separate).
    verification_job = None
    if envelope.body.candidate_claims or envelope.body.candidate_cards or envelope.body.task_outcome in (
        "supported",
        "refuted",
    ):
        verification_job = enqueue_verification(
            db,
            finding_id=envelope.finding_id,
            revision=envelope.revision,
            rule_version=envelope.rule_version,
            evidence_bundle_hash=envelope.evidence_bundle_hash,
            purpose=envelope.purpose,
            replicate_id=replicate_id,
        )

    # 6. Update attempt & task status on final receipt.
    if envelope.stage == "final":
        if attempt:
            ext_b = (envelope.extractor_pin or {}).get("backend")
            ext_m = (envelope.extractor_pin or {}).get("model")
            db.execute(
                """UPDATE attempts
                   SET status='REPORTED', extractor_backend=COALESCE(?, extractor_backend),
                       extractor_model=COALESCE(?, extractor_model), finished_at=?
                   WHERE attempt_id=?""",
                (ext_b, ext_m, now, envelope.attempt_id),
            )
        if task_id:
            db.execute(
                "UPDATE tasks SET status='REPORTED', updated_at=? WHERE task_id=?",
                (now, task_id),
            )

    event_kind = "FINDING_REPORTED" if envelope.stage == "early" else "ATTEMPT_FINISHED"
    priority = (
        "CRITICAL"
        if challenge_ids
        else "HIGH"
        if envelope.body.task_outcome in ("refuted", "inconclusive", "engineering_failed")
        else "NORMAL"
    )
    seq = emit(
        db,
        event_kind,
        {
            "receipt_id": receipt_id,
            "attempt_id": envelope.attempt_id,
            "task_id": task_id,
            "finding_id": envelope.finding_id,
            "revision": envelope.revision,
            "stage": envelope.stage,
            "task_outcome": envelope.body.task_outcome,
            "verification_job_id": verification_job["job_id"] if verification_job else None,
            "verification_deduped": verification_job["deduplicated"] if verification_job else None,
            "challenge_ids": challenge_ids,
        },
        branch_id,
    )
    enqueue_inbox(
        db,
        scope_id,
        seq,
        event_kind,
        priority,
        {
            "receipt_id": receipt_id,
            "attempt_id": envelope.attempt_id,
            "task_id": task_id,
            "finding_id": envelope.finding_id,
            "revision": envelope.revision,
            "task_outcome": envelope.body.task_outcome,
            "question": envelope.body.question,
            "observed": envelope.body.observed,
            "suggested_action": envelope.body.suggested_action,
            "reopen_when": envelope.body.reopen_when,
        },
        t0_ready_at=envelope.t0_ready_at,
        guard_applied_at=guard_applied_at,
    )
    return {
        "receipt_id": receipt_id,
        "deduplicated": False,
        "conflict": False,
        "is_late": False,
        "verification_job": verification_job,
        "challenge_ids": challenge_ids,
        "event_seq": seq,
    }


def commit_action(
    root: Path,
    db: sqlite3.Connection,
    proposal: dict,
    *,
    machine_ledger: MachineLedger | None = None,
    machine_cap: float | None = None,
    project_id: str | None = None,
) -> dict:
    """Validate authority, epochs, basis claims, dependencies, and budgets before committing (§13.4, V03-V04)."""
    scope_id = proposal["scope_id"]
    action_key = proposal["action_key"]
    decision_kind = proposal.get("decision_kind", "dispatch")
    owner_epoch = int(proposal["owner_epoch"])
    mandate_version = proposal.get("mandate_version")
    basis_versions: dict = proposal.get("basis_versions") or {}
    read_event_ids: list[int] = [int(x) for x in proposal.get("read_event_ids") or []]
    decision_record = proposal.get("decision_record")
    required_task_id = proposal.get("task_id")
    cost = proposal.get("cost")
    now = utcnow()

    # Idempotency check on action_key.
    existing = db.execute("SELECT * FROM decisions WHERE action_key=?", (action_key,)).fetchone()
    if existing:
        row = decode_row(existing)
        return {"status": "DUPLICATE", "decision_id": row["decision_id"], "decision": row}

    decision_id = f"DEC-{uuid4().hex[:10]}"
    cur_run_epoch = get_run_epoch(db)
    cur_policy_ver = get_policy_version(db)

    def reject(status: str, diff: dict) -> dict:
        db.execute(
            """INSERT INTO decisions(
                decision_id, scope_id, owner_epoch, run_epoch, policy_version,
                basis_versions_json, read_event_ids_json, action_key, decision_kind,
                decision_record_json, status, rejection_diff_json, created_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                decision_id,
                scope_id,
                owner_epoch,
                cur_run_epoch,
                cur_policy_ver,
                json.dumps(basis_versions, ensure_ascii=False),
                json.dumps(read_event_ids),
                action_key,
                decision_kind,
                json.dumps(decision_record, ensure_ascii=False) if decision_record else None,
                status,
                json.dumps(diff, ensure_ascii=False),
                now,
            ),
        )
        emit(
            db,
            "DECISION_REJECTED",
            {"decision_id": decision_id, "scope_id": scope_id, "status": status, "diff": diff},
        )
        return {"status": status, "decision_id": decision_id, "diff": diff}

    # 1. Authority & epoch checks (V03).
    scope = get_scope(db, scope_id)
    if scope is None:
        return reject("REJECTED_GUARD", {"reason": f"unknown_scope:{scope_id}"})
    if scope["status"] != "ACTIVE":
        return reject("REJECTED_GUARD", {"reason": f"scope_not_active:{scope['status']}"})
    if int(scope["owner_epoch"]) != owner_epoch:
        return reject(
            "REJECTED_STALE",
            {"reason": "stale_owner_epoch", "expected": owner_epoch, "current": scope["owner_epoch"]},
        )
    if mandate_version is not None and int(scope["mandate_version"]) != int(mandate_version):
        return reject(
            "REJECTED_STALE",
            {
                "reason": "stale_mandate_version",
                "expected": mandate_version,
                "current": scope["mandate_version"],
            },
        )
    if "run_epoch" in proposal and int(proposal["run_epoch"]) != cur_run_epoch:
        return reject(
            "REJECTED_STALE",
            {"reason": "stale_run_epoch", "expected": proposal["run_epoch"], "current": cur_run_epoch},
        )
    if "policy_version" in proposal and int(proposal["policy_version"]) != cur_policy_ver:
        return reject(
            "REJECTED_STALE",
            {
                "reason": "stale_policy_version",
                "expected": proposal["policy_version"],
                "current": cur_policy_ver,
            },
        )

    # 2. Synchronous basis claim validity & open-challenge guard (V04 / V05).
    stale_basis = {}
    for ref, expected_epoch in basis_versions.items():
        if "@" in ref and ref.rsplit("@", 1)[1].isdigit():
            cid, rev = ref.rsplit("@", 1)[0], int(ref.rsplit("@", 1)[1])
        else:
            cid, rev = ref, None
        claim = get_claim(db, cid, rev)
        if claim is None:
            stale_basis[ref] = {"error": "missing_claim"}
            continue
        if int(claim["validity_epoch"]) != int(expected_epoch):
            stale_basis[ref] = {
                "error": "validity_epoch_changed",
                "expected": expected_epoch,
                "current": claim["validity_epoch"],
            }
            continue
        usable, reasons = check_claim_usable(db, claim["claim_id"], claim["revision"])
        if not usable:
            stale_basis[ref] = {"error": "claim_not_usable", "reasons": reasons}
    if stale_basis:
        return reject("REJECTED_STALE", {"basis_diff": stale_basis})

    # 3. Also check explicit claim_refs without pinned epoch.
    for ref in proposal.get("claim_refs") or []:
        if "@" in ref and ref.rsplit("@", 1)[1].isdigit():
            cid, rev = ref.rsplit("@", 1)[0], int(ref.rsplit("@", 1)[1])
        else:
            cid, rev = ref, None
        usable, reasons = check_claim_usable(db, cid, rev)
        if not usable:
            return reject("REJECTED_GUARD", {"claim_ref": ref, "reasons": reasons})

    # 4. Execution dependencies check.
    if required_task_id:
        from .dependencies import evaluate_task_dependencies

        dep_status, dep_details = evaluate_task_dependencies(db, required_task_id)
        if dep_status != "SATISFIED":
            return reject(
                "REJECTED_GUARD", {"task_id": required_task_id, "dependency_status": dep_status, "details": dep_details}
            )

    # 5. Atomic budget ticket reservation (machine ledger first if configured).
    ticket = None
    machine_ticket = None
    if isinstance(cost, dict) and cost.get("amount"):
        unit = cost.get("unit", "call_slot")
        amount = float(cost["amount"])
        pool = cost.get("pool_id", "research")
        if machine_ledger is not None:
            try:
                machine_ticket = machine_ledger.reserve(
                    action_key, project_id or root.name, pool, amount, machine_cap, unit=unit
                )
            except ValueError as exc:
                return reject("REJECTED_GUARD", {"reason": "machine_budget", "detail": str(exc)})
        try:
            ticket = reserve_project_ticket(
                db,
                action_key,
                scope_id,
                pool,
                unit,
                amount,
                limit=cost.get("limit"),
                closing_reserve=float(cost.get("closing_reserve", 0.0)),
            )
        except ValueError as exc:
            if machine_ticket is not None and machine_ledger is not None:
                machine_ledger.release(action_key)
            return reject("REJECTED_GUARD", {"reason": "project_budget", "detail": str(exc)})

    # 6. Commit decision & mark handled inbox items.
    db.execute(
        """INSERT INTO decisions(
            decision_id, scope_id, owner_epoch, run_epoch, policy_version,
            basis_versions_json, read_event_ids_json, action_key, decision_kind,
            decision_record_json, status, rejection_diff_json, created_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'COMMITTED', NULL, ?)""",
        (
            decision_id,
            scope_id,
            owner_epoch,
            cur_run_epoch,
            cur_policy_ver,
            json.dumps(basis_versions, ensure_ascii=False),
            json.dumps(read_event_ids),
            action_key,
            decision_kind,
            json.dumps(decision_record, ensure_ascii=False) if decision_record else None,
            now,
        ),
    )
    if read_event_ids:
        ack_inbox(
            db,
            scope_id,
            owner_epoch,
            read_event_ids,
            decision_id,
            reason=proposal.get("reason", decision_kind),
            t4_effective_at=now,
        )
    emit(
        db,
        "DECISION_COMMITTED",
        {
            "decision_id": decision_id,
            "scope_id": scope_id,
            "decision_kind": decision_kind,
            "action_key": action_key,
            "handled_count": len(read_event_ids),
        },
    )
    return {
        "status": "COMMITTED",
        "decision_id": decision_id,
        "ticket": ticket,
        "machine_ticket": machine_ticket,
    }


def _delta_ms(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    try:
        dt = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000.0
        return round(max(0.0, dt), 3)
    except ValueError:
        return None


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * p)))
    return ordered[idx]


def latency_metrics(db: sqlite3.Connection) -> dict:
    """Compute T0-T4 latency telemetry and guard_applied_at without fabricating missing T0 (§13.2, V09)."""
    rows = [decode_row(r) for r in db.execute("SELECT * FROM inbox_items ORDER BY id")]
    t0_missing = sum(1 for r in rows if r["t0_ready_at"] is None)
    t0_t1 = [d for r in rows if (d := _delta_ms(r["t0_ready_at"], r["t1_recorded_at"])) is not None]
    t1_t2 = [d for r in rows if (d := _delta_ms(r["t1_recorded_at"], r["t2_visible_at"])) is not None]
    t2_t3 = [d for r in rows if (d := _delta_ms(r["t2_visible_at"], r["t3_handled_at"])) is not None]
    t3_t4 = [d for r in rows if (d := _delta_ms(r["t3_handled_at"], r["t4_effective_at"])) is not None]
    t1_guard = [d for r in rows if (d := _delta_ms(r["t1_recorded_at"], r["guard_applied_at"])) is not None]

    def summary(vals: list[float]) -> dict:
        return {"count": len(vals), "p50_ms": _percentile(vals, 0.5), "p95_ms": _percentile(vals, 0.95)}

    pending_count = sum(1 for r in rows if r["status"] in ("PENDING", "READ"))
    return {
        "total_inbox_items": len(rows),
        "pending_count": pending_count,
        "t0_missing_count": t0_missing,
        "t0_missing_rate": round(t0_missing / len(rows), 4) if rows else 0.0,
        "t0_to_t1": summary(t0_t1),
        "t1_to_t2": summary(t1_t2),
        "t2_to_t3": summary(t2_t3),
        "t3_to_t4": summary(t3_t4),
        "t1_to_guard": summary(t1_guard),
    }
