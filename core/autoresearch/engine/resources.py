"""Two-level resource allocation, fair direction scheduling, project tickets, and MachineLedger (§16.3-16.4, V07-V09)."""

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from ..config import config_path
from ..models.v2 import PoolConfig
from ..storage.db import decode_row, utcnow
from .scopes import top_level_direction_scope


class PoolAllocator:
    """Enforces pool quotas and prevents borrowing the sole planning/verification slot (§16.4)."""

    def __init__(self, max_parallel_workers: int, pool_config: PoolConfig | None = None):
        self.cfg = pool_config or PoolConfig()
        self.limits = self.cfg.scale_for(max_parallel_workers)
        self.max_total = max(1, int(max_parallel_workers))
        self.in_use: dict[str, int] = {
            "research": 0,
            "planning": 0,
            "verification": 0,
            "search": 0,
        }

    def total_in_use(self) -> int:
        return sum(self.in_use.values())

    def can_acquire(self, pool: str, *, allow_borrow: bool = False) -> bool:
        if self.total_in_use() >= self.max_total:
            return False
        if self.limits.get("shared_single_slot"):
            return self.total_in_use() == 0
        if self.in_use.get(pool, 0) < int(self.limits.get(pool, 1)):
            return True
        if allow_borrow and pool == "research":
            # Never borrow the sole reserved planning/verification slot for unbounded research (§16.4).
            reserved = 0
            if self.limits.get("planning", 0) == 1 and self.in_use["planning"] == 0:
                reserved += 1
            if self.limits.get("verification", 0) == 1 and self.in_use["verification"] == 0:
                reserved += 1
            return (self.max_total - self.total_in_use()) > reserved
        return False

    def acquire(self, pool: str, *, allow_borrow: bool = False) -> bool:
        if not self.can_acquire(pool, allow_borrow=allow_borrow):
            return False
        self.in_use[pool] = self.in_use.get(pool, 0) + 1
        return True

    def release(self, pool: str) -> None:
        if self.in_use.get(pool, 0) > 0:
            self.in_use[pool] -= 1


class FairDirectionScheduler:
    """Weighted fair queueing over top-level direction scopes with starvation aging (§16.3, V08).

    Spawning 100 children inside direction A NEVER increases A's weight, budget, or verified gain.
    """

    def __init__(self):
        self.dispatched_by_direction: dict[str, int] = {}

    def select_next_task(self, db: sqlite3.Connection) -> dict | None:
        rows = [
            decode_row(r)
            for r in db.execute(
                """SELECT * FROM tasks
                   WHERE status='READY' AND task_kind NOT IN ('HARVEST', 'VERIFY', 'SEARCH')
                   ORDER BY created_at ASC, task_id ASC"""
            )
        ]
        if not rows:
            return None
        by_dir: dict[str, list[dict]] = {}
        weights: dict[str, float] = {}
        for task in rows:
            scope = db.execute(
                "SELECT status FROM scopes WHERE scope_id=?", (task["owner_scope_id"],)
            ).fetchone()
            if scope and scope["status"] != "ACTIVE":
                continue
            d_id = top_level_direction_scope(db, task["owner_scope_id"])
            d_row = db.execute(
                "SELECT status, weight FROM scopes WHERE scope_id=?", (d_id,)
            ).fetchone()
            if d_row and d_row["status"] != "ACTIVE":
                continue
            weights[d_id] = max(0.01, float(d_row["weight"]) if d_row else 1.0)
            by_dir.setdefault(d_id, []).append(task)

        if not by_dir:
            return None

        # Choose top-level direction with lowest (dispatched / weight) ratio (weighted fair queue).
        # Break ties by oldest waiting task created_at so cold routes never starve.
        chosen_dir = min(
            by_dir.keys(),
            key=lambda d: (
                self.dispatched_by_direction.get(d, 0) / weights[d],
                by_dir[d][0]["created_at"],
                d,
            ),
        )
        # Within the chosen direction, prioritize critical/high tasks, then priority desc, then FIFO.
        tasks = by_dir[chosen_dir]
        tasks.sort(key=lambda t: (-float(t.get("priority", 0.5)), t["created_at"], t["task_id"]))
        chosen = tasks[0]
        self.dispatched_by_direction[chosen_dir] = self.dispatched_by_direction.get(chosen_dir, 0) + 1
        return chosen


# ---------------------------------------------------------------------------
# Project-Level Budget Reservations (§16.4)
# ---------------------------------------------------------------------------


def available_project_budget(
    db: sqlite3.Connection,
    limit: float,
    unit: str,
    *,
    closing_reserve: float = 0.0,
) -> float:
    settled = float(
        db.execute(
            "SELECT coalesce(sum(settled_amount), 0) FROM budget_reservations WHERE unit=? AND state='SETTLED'",
            (unit,),
        ).fetchone()[0]
    )
    reserved = float(
        db.execute(
            """SELECT coalesce(sum(reserved_amount), 0) FROM budget_reservations
               WHERE unit=? AND state IN ('RESERVED','UNCERTAIN')""",
            (unit,),
        ).fetchone()[0]
    )
    return float(limit) - settled - reserved - float(closing_reserve)


def reserve_project_ticket(
    db: sqlite3.Connection,
    operation_id: str,
    scope_id: str | None,
    pool_id: str,
    unit: str,
    amount: float,
    *,
    limit: float | None = None,
    closing_reserve: float = 0.0,
) -> dict:
    existing = db.execute(
        "SELECT * FROM budget_reservations WHERE operation_id=?", (operation_id,)
    ).fetchone()
    if existing:
        return decode_row(existing)
    if limit is not None:
        avail = available_project_budget(db, limit, unit, closing_reserve=closing_reserve)
        if avail < amount:
            raise ValueError(
                f"Insufficient project budget for unit={unit}: available={avail}, requested={amount}"
            )
    ticket_id = f"TKT-{uuid4().hex[:10]}"
    now = utcnow()
    db.execute(
        """INSERT INTO budget_reservations(
            ticket_id, operation_id, scope_id, pool_id, unit,
            reserved_amount, settled_amount, state, created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, ?, NULL, 'RESERVED', ?, ?)""",
        (ticket_id, operation_id, scope_id, pool_id, unit, float(amount), now, now),
    )
    row = db.execute("SELECT * FROM budget_reservations WHERE ticket_id=?", (ticket_id,)).fetchone()
    return decode_row(row)


def settle_project_ticket(db: sqlite3.Connection, operation_id: str, settled_amount: float) -> dict:
    now = utcnow()
    db.execute(
        """UPDATE budget_reservations
           SET settled_amount=?, state='SETTLED', updated_at=?
           WHERE operation_id=? AND state IN ('RESERVED','UNCERTAIN')""",
        (float(settled_amount), now, operation_id),
    )
    row = db.execute(
        "SELECT * FROM budget_reservations WHERE operation_id=?", (operation_id,)
    ).fetchone()
    return decode_row(row) if row else {}


def mark_ticket_uncertain(db: sqlite3.Connection, operation_id: str) -> dict:
    now = utcnow()
    db.execute(
        """UPDATE budget_reservations SET state='UNCERTAIN', updated_at=?
           WHERE operation_id=? AND state='RESERVED'""",
        (now, operation_id),
    )
    row = db.execute(
        "SELECT * FROM budget_reservations WHERE operation_id=?", (operation_id,)
    ).fetchone()
    return decode_row(row) if row else {}


def release_project_ticket(db: sqlite3.Connection, operation_id: str) -> dict:
    now = utcnow()
    db.execute(
        """UPDATE budget_reservations SET settled_amount=0.0, state='RELEASED', updated_at=?
           WHERE operation_id=? AND state IN ('RESERVED','UNCERTAIN')""",
        (now, operation_id),
    )
    row = db.execute(
        "SELECT * FROM budget_reservations WHERE operation_id=?", (operation_id,)
    ).fetchone()
    return decode_row(row) if row else {}


# ---------------------------------------------------------------------------
# Machine-Level Recoverable Reservation Ledger (outside all .arproj capsules — V07)
# ---------------------------------------------------------------------------


_LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS machine_reservations (
    ticket_id TEXT PRIMARY KEY,
    operation_id TEXT UNIQUE NOT NULL,
    project_id TEXT NOT NULL,
    pool_id TEXT NOT NULL,
    unit TEXT NOT NULL,
    reserved_amount REAL NOT NULL,
    settled_amount REAL,
    state TEXT NOT NULL CHECK (state IN ('RESERVED', 'SETTLED', 'UNCERTAIN', 'RELEASED')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_machine_res_state ON machine_reservations(state, unit);
"""


def default_machine_ledger_path() -> Path:
    path = config_path().with_name("machine_ledger.sqlite")
    if any(p.suffix.lower() == ".arproj" for p in path.resolve().parents):
        raise ValueError("machine_ledger.sqlite must live outside all .arproj capsules")
    return path


class MachineLedger:
    """Recoverable cross-project reservation ledger living in ~/.autoresearch/machine_ledger.sqlite."""

    def __init__(self, path: Path | None = None):
        self.path = (path or default_machine_ledger_path()).resolve()
        if any(p.suffix.lower() == ".arproj" for p in self.path.parents):
            raise ValueError("machine ledger must stay outside capsules")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(_LEDGER_DDL)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")
        return db

    def reserve(
        self,
        operation_id: str,
        project_id: str,
        pool_id: str,
        amount: float,
        cap: float | None,
        unit: str = "call_slot",
    ) -> dict:
        now = utcnow()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                existing = db.execute(
                    "SELECT * FROM machine_reservations WHERE operation_id=?", (operation_id,)
                ).fetchone()
                if existing:
                    db.commit()
                    return decode_row(existing)
                if cap is not None:
                    used = float(
                        db.execute(
                            """SELECT coalesce(sum(reserved_amount), 0)
                               FROM machine_reservations
                               WHERE unit=? AND state IN ('RESERVED','UNCERTAIN')""",
                            (unit,),
                        ).fetchone()[0]
                    )
                    if used + float(amount) > float(cap):
                        raise ValueError(
                            f"Machine hard cap exceeded for unit={unit}: used={used}, requested={amount}, cap={cap}"
                        )
                ticket_id = f"MTKT-{uuid4().hex[:10]}"
                db.execute(
                    """INSERT INTO machine_reservations(
                        ticket_id, operation_id, project_id, pool_id, unit,
                        reserved_amount, settled_amount, state, created_at, updated_at
                    ) VALUES(?, ?, ?, ?, ?, ?, NULL, 'RESERVED', ?, ?)""",
                    (ticket_id, operation_id, project_id, pool_id, unit, float(amount), now, now),
                )
                row = db.execute(
                    "SELECT * FROM machine_reservations WHERE ticket_id=?", (ticket_id,)
                ).fetchone()
                db.commit()
                return decode_row(row)
            except BaseException:
                db.rollback()
                raise

    def settle(self, operation_id: str, settled_amount: float) -> dict:
        now = utcnow()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    """UPDATE machine_reservations
                       SET settled_amount=?, state='SETTLED', updated_at=?
                       WHERE operation_id=? AND state IN ('RESERVED','UNCERTAIN')""",
                    (float(settled_amount), now, operation_id),
                )
                row = db.execute(
                    "SELECT * FROM machine_reservations WHERE operation_id=?", (operation_id,)
                ).fetchone()
                db.commit()
                return decode_row(row) if row else {}
            except BaseException:
                db.rollback()
                raise

    def mark_uncertain(self, operation_id: str) -> dict:
        now = utcnow()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    """UPDATE machine_reservations SET state='UNCERTAIN', updated_at=?
                       WHERE operation_id=? AND state='RESERVED'""",
                    (now, operation_id),
                )
                row = db.execute(
                    "SELECT * FROM machine_reservations WHERE operation_id=?", (operation_id,)
                ).fetchone()
                db.commit()
                return decode_row(row) if row else {}
            except BaseException:
                db.rollback()
                raise

    def release(self, operation_id: str) -> dict:
        now = utcnow()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    """UPDATE machine_reservations
                       SET settled_amount=0.0, state='RELEASED', updated_at=?
                       WHERE operation_id=? AND state IN ('RESERVED','UNCERTAIN')""",
                    (now, operation_id),
                )
                row = db.execute(
                    "SELECT * FROM machine_reservations WHERE operation_id=?", (operation_id,)
                ).fetchone()
                db.commit()
                return decode_row(row) if row else {}
            except BaseException:
                db.rollback()
                raise

    def recover_all(self) -> dict:
        """Return all RESERVED/UNCERTAIN tickets across ALL projects for restart recovery (V07)."""
        with closing(self._connect()) as db:
            rows = [
                decode_row(r)
                for r in db.execute(
                    """SELECT * FROM machine_reservations
                       WHERE state IN ('RESERVED','UNCERTAIN')
                       ORDER BY created_at ASC"""
                )
            ]
        by_unit: dict[str, float] = {}
        for row in rows:
            u = row["unit"]
            by_unit[u] = by_unit.get(u, 0.0) + float(row["reserved_amount"])
        return {
            "active_tickets": rows,
            "uncertain_count": sum(1 for r in rows if r["state"] == "UNCERTAIN"),
            "reserved_count": sum(1 for r in rows if r["state"] == "RESERVED"),
            "held_by_unit": by_unit,
        }


def accounting_boundary(machine_hard_cap: bool) -> dict:
    """Explicitly report enforcement boundary so the workbench never overclaims (§16.4, V07)."""
    if machine_hard_cap:
        return {
            "boundary": "machine_hard_cap",
            "cross_project_enforcement": True,
            "note": "Enforces recoverable MachineLedger caps across projects sharing this service.",
        }
    return {
        "boundary": "project_only",
        "cross_project_enforcement": False,
        "note": "Only enforces per-project caps; isolated CLI processes are not covered by a machine-wide cap.",
    }
