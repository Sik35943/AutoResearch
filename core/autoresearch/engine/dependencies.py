"""Execution dependency graph: ALL / ANY / OPTIONAL with cycle rejection (§11.1)."""

import json
import sqlite3
from uuid import uuid4

from ..storage.db import decode_row, emit, utcnow


def _has_task_path(db: sqlite3.Connection, start_task: str, target_task: str) -> bool:
    """DFS over hard (ALL/ANY) task->task execution dependencies."""
    stack = [start_task]
    seen = set()
    while stack:
        current = stack.pop()
        if current == target_task:
            return True
        if current in seen:
            continue
        seen.add(current)
        rows = db.execute(
            """SELECT target_id FROM execution_dependencies
               WHERE task_id=? AND target_kind='task' AND mode IN ('ALL','ANY')""",
            (current,),
        )
        for row in rows:
            stack.append(row[0])
    return False


def add_dependency(
    db: sqlite3.Connection,
    task_id: str,
    scope_id: str,
    dep_group_id: str,
    mode: str,
    target_kind: str,
    target_id: str,
    *,
    is_mandatory_guard: bool = False,
    expected_scope: list[str] | tuple[str, ...] = (),
    deadline_at: str | None = None,
) -> str:
    """Register an execution dependency. Rejects mandatory guards in ANY and hard wait cycles."""
    if mode not in ("ALL", "ANY", "OPTIONAL"):
        raise ValueError(f"Unsupported dependency mode: {mode}")
    if is_mandatory_guard and mode == "ANY":
        raise ValueError("Mandatory safety/refutation guards cannot be placed inside an ANY group")
    if (
        target_kind == "task"
        and mode in ("ALL", "ANY")
        and (target_id == task_id or _has_task_path(db, target_id, task_id))
    ):
        raise ValueError("Execution dependency cycle")
    dep_id = f"DEP-{uuid4().hex[:10]}"
    now = utcnow()
    db.execute(
        """INSERT INTO execution_dependencies(
            id, task_id, scope_id, dep_group_id, mode, is_mandatory_guard,
            target_kind, target_id, expected_scope_json, status, deadline_at,
            created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'WAITING', ?, ?, ?)""",
        (
            dep_id,
            task_id,
            scope_id,
            dep_group_id,
            mode,
            int(bool(is_mandatory_guard)),
            target_kind,
            target_id,
            json.dumps(list(expected_scope), ensure_ascii=False),
            deadline_at,
            now,
            now,
        ),
    )
    if mode in ("ALL", "ANY"):
        db.execute(
            "UPDATE tasks SET status='WAITING', updated_at=? WHERE task_id=? AND status='READY'",
            (now, task_id),
        )
    return dep_id


def evaluate_task_dependencies(db: sqlite3.Connection, task_id: str) -> tuple[str, dict]:
    """Return ('SATISFIED'|'WAITING'|'UNSATISFIABLE', details)."""
    rows = [
        decode_row(r)
        for r in db.execute(
            "SELECT * FROM execution_dependencies WHERE task_id=? ORDER BY dep_group_id, id",
            (task_id,),
        )
    ]
    if not rows:
        return "SATISFIED", {"groups": {}}
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["dep_group_id"], []).append(row)

    waiting = []
    unsatisfiable = []
    summary = {}
    for group_id, items in groups.items():
        all_items = [x for x in items if x["mode"] == "ALL"]
        any_items = [x for x in items if x["mode"] == "ANY"]
        group_state = "SATISFIED"
        for item in all_items:
            if item["status"] in ("FAILED", "UNSATISFIABLE"):
                group_state = "UNSATISFIABLE"
                unsatisfiable.append(item["id"])
            elif item["status"] == "WAITING":
                if group_state == "SATISFIED":
                    group_state = "WAITING"
                waiting.append(item["id"])
        if any_items and group_state != "UNSATISFIABLE":
            if any(x["status"] == "SATISFIED" for x in any_items):
                pass
            elif any(x["status"] == "WAITING" for x in any_items):
                group_state = "WAITING"
                waiting.extend(x["id"] for x in any_items if x["status"] == "WAITING")
            else:
                group_state = "UNSATISFIABLE"
                unsatisfiable.extend(x["id"] for x in any_items)
        summary[group_id] = group_state

    if unsatisfiable:
        return "UNSATISFIABLE", {"groups": summary, "unsatisfiable": unsatisfiable}
    if waiting:
        return "WAITING", {"groups": summary, "waiting": waiting}
    return "SATISFIED", {"groups": summary}


def notify_target_resolved(
    db: sqlite3.Connection,
    target_kind: str,
    target_id: str,
    status: str,
    ref: str | None = None,
) -> list[dict]:
    """Update WAITING dependencies targeting (target_kind, target_id) and wake/escalate tasks."""
    from .delivery import enqueue_inbox

    if status not in ("SATISFIED", "FAILED", "UNSATISFIABLE"):
        raise ValueError(f"Invalid dependency resolution status: {status}")
    now = utcnow()
    rows = db.execute(
        """SELECT DISTINCT task_id, scope_id FROM execution_dependencies
           WHERE target_kind=? AND target_id=? AND status='WAITING'""",
        (target_kind, target_id),
    ).fetchall()
    db.execute(
        """UPDATE execution_dependencies
           SET status=?, satisfied_by_ref=COALESCE(?, satisfied_by_ref), updated_at=?
           WHERE target_kind=? AND target_id=? AND status='WAITING'""",
        (status, ref, now, target_kind, target_id),
    )
    outcomes = []
    for row in rows:
        task_id, scope_id = row["task_id"], row["scope_id"]
        verdict, details = evaluate_task_dependencies(db, task_id)
        if verdict == "SATISFIED":
            updated = db.execute(
                "UPDATE tasks SET status='READY', updated_at=? WHERE task_id=? AND status='WAITING'",
                (now, task_id),
            )
            if updated.rowcount:
                seq = emit(
                    db,
                    "DEPENDENCY_SATISFIED",
                    {"task_id": task_id, "target_kind": target_kind, "target_id": target_id},
                )
                enqueue_inbox(
                    db,
                    scope_id,
                    seq,
                    "EVIDENCE_READY",
                    "NORMAL",
                    {"task_id": task_id, "target_kind": target_kind, "target_id": target_id},
                )
        elif verdict == "UNSATISFIABLE":
            seq = emit(
                db,
                "DEPENDENCY_UNSATISFIABLE",
                {
                    "task_id": task_id,
                    "target_kind": target_kind,
                    "target_id": target_id,
                    "details": details,
                },
            )
            enqueue_inbox(
                db,
                scope_id,
                seq,
                "DEPENDENCY_UNSATISFIABLE",
                "HIGH",
                {
                    "task_id": task_id,
                    "target_kind": target_kind,
                    "target_id": target_id,
                    "details": details,
                },
            )
        outcomes.append({"task_id": task_id, "scope_id": scope_id, "verdict": verdict})
    return outcomes
