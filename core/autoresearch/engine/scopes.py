"""Responsibility Tree (Scopes), ownership epochs, handoffs, and scoped memory (§11.1-11.3)."""

import json
import sqlite3
from uuid import uuid4

from ..storage.db import decode_row, emit, utcnow
from ..storage.migrations import GLOBAL_SCOPE_ID


def get_scope(db: sqlite3.Connection, scope_id: str) -> dict | None:
    row = db.execute("SELECT * FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    return decode_row(row) if row else None


def ensure_global_scope(db: sqlite3.Connection, mandate: dict | None = None) -> dict:
    now = utcnow()
    existing = get_scope(db, GLOBAL_SCOPE_ID)
    if existing is None:
        db.execute(
            """INSERT INTO scopes(
                scope_id, parent_scope_id, root_branch_id, depth, owner_epoch, mandate_version,
                mandate_json, status, weight, created_at, updated_at
            ) VALUES(?, NULL, NULL, 0, 1, 1, ?, 'ACTIVE', 1.0, ?, ?)""",
            (GLOBAL_SCOPE_ID, json.dumps(mandate or {}, ensure_ascii=False), now, now),
        )
        emit(db, "SCOPE_CREATED", {"scope_id": GLOBAL_SCOPE_ID, "depth": 0})
        return get_scope(db, GLOBAL_SCOPE_ID)
    if mandate is not None:
        db.execute(
            "UPDATE scopes SET mandate_json=?, updated_at=? WHERE scope_id=?",
            (json.dumps(mandate, ensure_ascii=False), now, GLOBAL_SCOPE_ID),
        )
        existing = get_scope(db, GLOBAL_SCOPE_ID)
    return existing


def create_scope(
    db: sqlite3.Connection,
    parent_scope_id: str,
    root_branch_id: str | None = None,
    mandate: dict | None = None,
    weight: float = 1.0,
    budget_limit: dict | None = None,
    *,
    scope_id: str | None = None,
    max_depth: int = 1,
    reopen_when: list[str] | None = None,
) -> dict:
    """Create a child responsibility scope, degrading to parent if max_depth would be exceeded."""
    parent = get_scope(db, parent_scope_id)
    if parent is None:
        raise ValueError(f"Unknown parent scope: {parent_scope_id}")
    new_depth = parent["depth"] + 1
    if new_depth > max_depth:
        # Plan A graceful degradation when max_scope_depth == 0 or depth cap reached.
        return parent
    sid = scope_id or (f"S-{root_branch_id}" if root_branch_id else f"S-{uuid4().hex[:8]}")
    if existing := get_scope(db, sid):
        return existing
    now = utcnow()
    db.execute(
        """INSERT INTO scopes(
            scope_id, parent_scope_id, root_branch_id, depth, owner_epoch, mandate_version,
            mandate_json, status, weight, budget_limit_json, budget_used_json, reopen_when_json,
            created_at, updated_at
        ) VALUES(?, ?, ?, ?, 1, 1, ?, 'ACTIVE', ?, ?, '{}', ?, ?, ?)""",
        (
            sid,
            parent_scope_id,
            root_branch_id,
            new_depth,
            json.dumps(mandate or {}, ensure_ascii=False),
            float(weight),
            json.dumps(budget_limit or {}, ensure_ascii=False),
            json.dumps(reopen_when or [], ensure_ascii=False),
            now,
            now,
        ),
    )
    emit(
        db,
        "SCOPE_CREATED",
        {"scope_id": sid, "parent_scope_id": parent_scope_id, "depth": new_depth, "weight": weight},
        root_branch_id,
    )
    return get_scope(db, sid)


def handoff_scope(
    db: sqlite3.Connection,
    scope_id: str,
    new_owner: str,
    reason: str = "",
    *,
    from_owner: str = "",
    bump_mandate: bool = False,
) -> dict:
    """Atomically increment owner_epoch and transfer all PENDING/READ unhandled inbox items (§11.3, V03)."""
    scope = get_scope(db, scope_id)
    if scope is None:
        raise ValueError(f"Unknown scope: {scope_id}")
    old_epoch = int(scope["owner_epoch"])
    new_epoch = old_epoch + 1
    mandate_version = int(scope["mandate_version"]) + (1 if bump_mandate else 0)
    unhandled = [
        int(row[0])
        for row in db.execute(
            "SELECT event_id FROM inbox_items WHERE scope_id=? AND status IN ('PENDING','READ') ORDER BY id",
            (scope_id,),
        )
    ]
    active_tasks = [
        row[0]
        for row in db.execute(
            """SELECT task_id FROM tasks
               WHERE owner_scope_id=? AND status IN ('READY','LEASED','RUNNING','WAITING','UNCERTAIN')
               ORDER BY task_id""",
            (scope_id,),
        )
    ]
    now = utcnow()
    db.execute(
        """UPDATE scopes SET owner_epoch=?, mandate_version=?, updated_at=?
           WHERE scope_id=?""",
        (new_epoch, mandate_version, now, scope_id),
    )
    db.execute(
        """INSERT INTO scope_handoffs(
            scope_id, from_epoch, to_epoch, from_owner, to_owner,
            transferred_inbox_ids_json, active_task_ids_json, mandate_version, reason, created_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            scope_id,
            old_epoch,
            new_epoch,
            from_owner,
            new_owner,
            json.dumps(unhandled),
            json.dumps(active_tasks),
            mandate_version,
            reason,
            now,
        ),
    )
    emit(
        db,
        "SCOPE_HANDED_OFF",
        {
            "scope_id": scope_id,
            "from_epoch": old_epoch,
            "to_epoch": new_epoch,
            "to_owner": new_owner,
            "transferred_count": len(unhandled),
            "active_task_count": len(active_tasks),
            "reason": reason,
        },
        scope["root_branch_id"],
    )
    return {
        "scope_id": scope_id,
        "from_epoch": old_epoch,
        "to_epoch": new_epoch,
        "mandate_version": mandate_version,
        "transferred_event_ids": unhandled,
        "active_task_ids": active_tasks,
    }


def close_scope(
    db: sqlite3.Connection,
    scope_id: str,
    successor_scope_id: str | None = None,
    reason: str = "",
) -> dict:
    """Close a scope while designating where late events should route (§11.3)."""
    scope = get_scope(db, scope_id)
    if scope is None:
        raise ValueError(f"Unknown scope: {scope_id}")
    if scope_id == GLOBAL_SCOPE_ID and successor_scope_id is not None:
        raise ValueError("Global scope cannot specify a successor")
    successor = successor_scope_id or scope["parent_scope_id"]
    if successor is not None and get_scope(db, successor) is None:
        raise ValueError(f"Unknown successor scope: {successor}")
    now = utcnow()
    db.execute(
        "UPDATE scopes SET status='CLOSED', successor_scope_id=?, updated_at=? WHERE scope_id=?",
        (successor, now, scope_id),
    )
    emit(
        db,
        "SCOPE_CLOSED",
        {"scope_id": scope_id, "successor_scope_id": successor, "reason": reason},
        scope["root_branch_id"],
    )
    return get_scope(db, scope_id)


def pause_scope(db: sqlite3.Connection, scope_id: str, reason: str = "manual") -> dict:
    scope = get_scope(db, scope_id)
    if scope is None:
        raise ValueError(f"Unknown scope: {scope_id}")
    if scope["status"] == "CLOSED":
        raise ValueError("Cannot pause a closed scope")
    now = utcnow()
    db.execute(
        "UPDATE scopes SET status='PAUSED', updated_at=? WHERE scope_id=?",
        (now, scope_id),
    )
    emit(
        db,
        "SCOPE_PAUSED",
        {"scope_id": scope_id, "reason": reason},
        scope["root_branch_id"],
    )
    return get_scope(db, scope_id)


def resume_scope(db: sqlite3.Connection, scope_id: str) -> dict:
    scope = get_scope(db, scope_id)
    if scope is None:
        raise ValueError(f"Unknown scope: {scope_id}")
    if scope["status"] == "CLOSED":
        raise ValueError("Cannot resume a closed scope")
    now = utcnow()
    db.execute(
        "UPDATE scopes SET status='ACTIVE', updated_at=? WHERE scope_id=?",
        (now, scope_id),
    )
    emit(db, "SCOPE_RESUMED", {"scope_id": scope_id}, scope["root_branch_id"])
    return get_scope(db, scope_id)


def resolve_live_recipient(db: sqlite3.Connection, scope_id: str | None) -> str | None:
    """Walk successor/parent links to find the nearest ACTIVE scope, or None if all closed."""
    visited = set()
    current_id = scope_id or GLOBAL_SCOPE_ID
    while current_id and current_id not in visited:
        visited.add(current_id)
        scope = get_scope(db, current_id)
        if scope is None:
            return None
        if scope["status"] == "ACTIVE":
            return scope["scope_id"]
        current_id = scope["successor_scope_id"] or scope["parent_scope_id"]
    return None


def top_level_direction_scope(db: sqlite3.Connection, scope_id: str) -> str:
    """Return the depth-1 direction scope owning scope_id (or scope_id if depth <= 1)."""
    current = get_scope(db, scope_id)
    if current is None:
        return GLOBAL_SCOPE_ID
    visited = set()
    while current["depth"] > 1 and current["parent_scope_id"]:
        if current["scope_id"] in visited:
            break
        visited.add(current["scope_id"])
        parent = get_scope(db, current["parent_scope_id"])
        if parent is None:
            break
        current = parent
    return current["scope_id"]


def update_scope_memory(
    db: sqlite3.Connection,
    scope_id: str,
    summary: str,
    source_seq: int,
    omissions: list[str] | tuple[str, ...] = (),
) -> dict:
    scope = get_scope(db, scope_id)
    if scope is None:
        raise ValueError(f"Unknown scope: {scope_id}")
    now = utcnow()
    version = int(scope["memory_version"]) + 1
    db.execute(
        """UPDATE scopes SET memory_summary=?, memory_version=?, memory_source_seq=?,
           memory_omissions_json=?, updated_at=? WHERE scope_id=?""",
        (
            summary,
            version,
            int(source_seq),
            json.dumps(list(omissions), ensure_ascii=False),
            now,
            scope_id,
        ),
    )
    return get_scope(db, scope_id)
