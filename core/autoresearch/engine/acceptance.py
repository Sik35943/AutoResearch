"""Structured acceptance criteria and independent 4-axis completion status (§17.2, V12)."""

import json
import sqlite3

from ..storage.db import decode_row, emit, state, utcnow
from .evidence import check_claim_usable, get_claim
from .resources import accounting_boundary


def sync_acceptance_items(db: sqlite3.Connection, problem) -> list[dict]:
    """Create immutable original_text acceptance items from Problem.success_criteria."""
    now = utcnow()
    criteria = problem.success_criteria if hasattr(problem, "success_criteria") else problem.get("success_criteria", [])
    for idx, criterion in enumerate(criteria, 1):
        text = str(criterion).strip()
        if not text:
            continue
        item_id = f"G{idx}"
        db.execute(
            """INSERT OR IGNORE INTO acceptance_items(
                item_id, version, original_text, task_namespace, status, created_at, updated_at
            ) VALUES(?, 1, ?, 'main', 'UNEVALUATED', ?, ?)""",
            (item_id, text, now, now),
        )
    return [decode_row(r) for r in db.execute("SELECT * FROM acceptance_items ORDER BY item_id")]


def register_acceptance_item(
    db: sqlite3.Connection,
    item_id: str,
    original_text: str,
    *,
    task_namespace: str = "main",
    accepts_refutation: bool = False,
    requires_human_confirm: bool = False,
    scope_conditions: list[str] | tuple[str, ...] = (),
    required_evidence_types: list[str] | tuple[str, ...] = (),
    exclusions: list[str] | tuple[str, ...] = (),
) -> dict:
    """Register a custom acceptance item with explicit namespace isolation (e.g., G2 vs O1 — V12)."""
    now = utcnow()
    db.execute(
        """INSERT OR IGNORE INTO acceptance_items(
            item_id, version, original_text, required_evidence_types_json, exclusions_json,
            scope_conditions_json, accepts_refutation, requires_human_confirm,
            task_namespace, status, created_at, updated_at
        ) VALUES(?, 1, ?, ?, ?, ?, ?, ?, ?, 'UNEVALUATED', ?, ?)""",
        (
            item_id,
            original_text,
            json.dumps(list(required_evidence_types), ensure_ascii=False),
            json.dumps(list(exclusions), ensure_ascii=False),
            json.dumps(list(scope_conditions), ensure_ascii=False),
            int(bool(accepts_refutation)),
            int(bool(requires_human_confirm)),
            task_namespace,
            now,
            now,
        ),
    )
    row = db.execute("SELECT * FROM acceptance_items WHERE item_id=?", (item_id,)).fetchone()
    return decode_row(row)


def bind_claim_to_acceptance(
    db: sqlite3.Connection, item_id: str, claim_id: str, revision: int = 1
) -> dict:
    """Bind a verified claim to an acceptance item, enforcing matching task_namespace (V12)."""
    item_row = db.execute("SELECT * FROM acceptance_items WHERE item_id=?", (item_id,)).fetchone()
    if item_row is None:
        raise ValueError(f"Unknown acceptance item: {item_id}")
    item = decode_row(item_row)
    claim = get_claim(db, claim_id, revision)
    if claim is None:
        raise ValueError(f"Unknown claim revision: {claim_id}@{revision}")
    if claim["task_namespace"] != item["task_namespace"]:
        raise ValueError(
            f"Namespace mismatch: claim {claim_id}@{revision} belongs to '{claim['task_namespace']}', "
            f"cannot bind to acceptance item {item_id} in '{item['task_namespace']}'"
        )
    usable, reasons = check_claim_usable(db, claim_id, revision)
    if not usable:
        raise ValueError(f"Cannot bind unusable claim {claim_id}@{revision}: {reasons}")
    ref = f"{claim_id}@{revision}"
    refs = list(dict.fromkeys([*(item.get("bound_claim_refs") or []), ref]))
    now = utcnow()
    db.execute(
        "UPDATE acceptance_items SET bound_claim_refs_json=?, updated_at=? WHERE item_id=?",
        (json.dumps(refs, ensure_ascii=False), now, item_id),
    )
    emit(db, "ACCEPTANCE_CLAIM_BOUND", {"item_id": item_id, "claim_ref": ref})
    row = db.execute("SELECT * FROM acceptance_items WHERE item_id=?", (item_id,)).fetchone()
    return decode_row(row)


def evaluate_acceptance(db: sqlite3.Connection) -> dict:
    """Synchronously evaluate every acceptance item against live claim validity & open challenges."""
    items = [decode_row(r) for r in db.execute("SELECT * FROM acceptance_items ORDER BY item_id")]
    if not items:
        return {"overall": "UNEVALUATED", "items": [], "all_satisfied": False, "blockers": []}

    now = utcnow()
    blockers = []
    results = []
    for item in items:
        refs = item.get("bound_claim_refs") or []
        if not refs:
            new_status = "UNEVALUATED"
            item_reasons = ["no_bound_claims"]
        else:
            all_usable = True
            has_refutation = False
            item_reasons = []
            for ref in refs:
                if "@" in ref and ref.rsplit("@", 1)[1].isdigit():
                    cid, rev = ref.rsplit("@", 1)[0], int(ref.rsplit("@", 1)[1])
                else:
                    cid, rev = ref, None
                claim = get_claim(db, cid, rev)
                if claim and claim["claim_type"] == "counterexample_negative":
                    has_refutation = True
                usable, reasons = check_claim_usable(db, cid, rev)
                if not usable:
                    all_usable = False
                    item_reasons.extend(reasons)
            if not all_usable:
                new_status = "INSUFFICIENT_EVIDENCE"
            elif has_refutation and not item["accepts_refutation"]:
                new_status = "REFUTED"
            elif item["requires_human_confirm"] and not item["human_confirmed"]:
                new_status = "CONDITIONAL"
                item_reasons.append("awaiting_human_confirmation")
            else:
                new_status = "SATISFIED"
        db.execute(
            "UPDATE acceptance_items SET status=?, updated_at=? WHERE item_id=?",
            (new_status, now, item["item_id"]),
        )
        if new_status != "SATISFIED":
            blockers.append(f"{item['item_id']}:{new_status}")
        results.append(
            {
                "item_id": item["item_id"],
                "original_text": item["original_text"],
                "task_namespace": item["task_namespace"],
                "status": new_status,
                "bound_claim_refs": refs,
                "accepts_refutation": bool(item["accepts_refutation"]),
                "requires_human_confirm": bool(item["requires_human_confirm"]),
                "reasons": item_reasons,
            }
        )

    statuses = {r["status"] for r in results}
    if statuses == {"SATISFIED"}:
        overall = "SATISFIED"
    elif "REFUTED" in statuses:
        overall = "REFUTED"
    elif statuses <= {"SATISFIED", "CONDITIONAL"}:
        overall = "CONDITIONAL"
    elif "INSUFFICIENT_EVIDENCE" in statuses:
        overall = "INSUFFICIENT_EVIDENCE"
    else:
        overall = "UNEVALUATED"

    return {
        "overall": overall,
        "all_satisfied": overall == "SATISFIED",
        "items": results,
        "blockers": blockers,
    }


def compute_four_axis_status(db: sqlite3.Connection, manifest) -> dict:
    """Compute independent scientific, execution, accounting, and deliverable axes (§17.2)."""
    acc = evaluate_acceptance(db)
    run = state(db)
    run_status = run["status"]

    if run_status in ("RUNNING", "INITIALIZING"):
        exec_status = "RUNNING"
    elif run_status == "PAUSING":
        exec_status = "STOPPED_DISPATCH"
    elif run_status in ("PAUSED", "PAUSED_ON_ERROR"):
        exec_status = "PAUSED"
    elif run_status == "COMPLETED":
        exec_status = "FINISHED"
    else:
        exec_status = "IDLE"

    uncertain = db.execute(
        "SELECT count(*) FROM budget_reservations WHERE state='UNCERTAIN'"
    ).fetchone()[0]
    reserved = db.execute(
        "SELECT count(*) FROM budget_reservations WHERE state='RESERVED'"
    ).fetchone()[0]
    if uncertain > 0:
        acct_status = "UNCERTAIN_HOLD"
    elif reserved > 0:
        acct_status = "PENDING_RECONCILE"
    else:
        acct_status = "SETTLED"

    open_challenges = db.execute(
        "SELECT count(*) FROM claim_challenges WHERE status='OPEN' AND severity='CRITICAL'"
    ).fetchone()[0]
    retracted_claims = db.execute(
        "SELECT count(*) FROM claim_revisions WHERE validity_status='RETRACTED'"
    ).fetchone()[0]

    if open_challenges > 0:
        deliv_status = "NEEDS_REVISION"
    elif acc["overall"] == "SATISFIED" and acct_status == "SETTLED":
        deliv_status = "INTERNAL_REVIEWABLE"
    elif retracted_claims > 0:
        deliv_status = "NEEDS_REVISION"
    else:
        deliv_status = "DRAFT"

    boundary = accounting_boundary(bool(manifest.execution.architecture.machine_hard_cap))
    return {
        "scientific_status": acc["overall"],
        "execution_status": exec_status,
        "accounting_status": acct_status,
        "deliverable_status": deliv_status,
        "accounting_boundary": boundary["boundary"],
        "items": acc["items"],
        "open_challenges": int(open_challenges),
        "uncertain_tickets": int(uncertain),
        "blockers": acc["blockers"],
    }
