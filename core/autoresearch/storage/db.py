"""SQLite is authoritative. A transactional outbox recovers interrupted file writes."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

SCHEMA = Path(__file__).with_name("schema.sql")


def utcnow() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def encode_row(values: dict) -> dict:
    return dict(
        (k + "_json", json.dumps(v, ensure_ascii=False)) if isinstance(v, (dict, list)) else (k, v)
        for k, v in values.items()
    )


def decode_row(row: sqlite3.Row) -> dict:
    return {
        k.removesuffix("_json"): json.loads(v) if (k.endswith("_json") and v is not None) else v
        for k, v in dict(row).items()
    }


CURRENT_DB_VERSION = 2


def connect(root: Path) -> sqlite3.Connection:
    from .migrations import ensure_v2_bootstrap, execute_v2_schema, migrate_v1_to_v2

    path = root / "state.sqlite"
    for candidate in (path, root / "state.sqlite-wal", root / "state.sqlite-shm"):
        if candidate.is_symlink() or candidate.is_junction():
            raise ValueError("linked database")
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
            PRAGMA journal_mode = WAL;
            PRAGMA foreign_keys = ON;
            PRAGMA synchronous = NORMAL;
            PRAGMA trusted_schema = OFF;
        """)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > CURRENT_DB_VERSION:
            raise ValueError("unsupported database version")
        if version == 0:
            db.executescript(SCHEMA.read_text(encoding="utf8"))
            db.execute("BEGIN IMMEDIATE")
            try:
                execute_v2_schema(db)
                db.execute(
                    "INSERT OR IGNORE INTO run_state(id,status,updated_at) VALUES(1,'IDLE',?)",
                    (utcnow(),),
                )
                ensure_v2_bootstrap(db, root)
                db.execute(f"PRAGMA user_version={CURRENT_DB_VERSION}")
                db.commit()
            except BaseException:
                db.rollback()
                raise
        elif version == 1:
            db.execute("BEGIN IMMEDIATE")
            try:
                migrate_v1_to_v2(db, root)
                db.commit()
            except BaseException:
                db.rollback()
                raise
        flush_files(db)
    except BaseException:
        db.close()
        raise
    return db


def db_root(db: sqlite3.Connection) -> Path:
    return Path(db.execute("PRAGMA database_list").fetchone()["file"]).parent


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False, prefix=".ar-tmp-") as f:
            tmp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def stage_write(db: sqlite3.Connection, path: Path, data: bytes) -> None:
    from .capsule import to_uri

    uri = to_uri(db_root(db), path)
    db.execute("INSERT OR REPLACE INTO pending_files(uri,data) VALUES(?,?)", (uri, data))
    if not db.in_transaction:
        flush_files(db)


def flush_files(db: sqlite3.Connection) -> None:
    from .capsule import resolve_uri

    if not db.execute("SELECT 1 FROM pending_files LIMIT 1").fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        root = db_root(db)
        for uri, data in db.execute("SELECT uri,data FROM pending_files"):
            if (
                not uri.startswith(
                    (
                        "capsule://blackboard/",
                        "capsule://branches/",
                        "capsule://artifacts/",
                        "capsule://references/",
                        "capsule://blobs/",
                    )
                )
                and uri != "capsule://manifest.yaml"
            ):
                raise ValueError("invalid projection destination")
            atomic_write(resolve_uri(root, uri), data)
        db.execute("DELETE FROM pending_files")
        db.commit()
    except BaseException:
        db.rollback()
        raise


@contextmanager
def transaction(db: sqlite3.Connection):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    flush_files(db)


def emit(
    db: sqlite3.Connection,
    event_type: str,
    payload: dict | None = None,
    branch_id: str | None = None,
    actor_role: str | None = None,
) -> int:
    return db.execute(
        "INSERT INTO events(timestamp,event_type,branch_id,actor_role,payload_json) VALUES(?,?,?,?,?)",
        (
            utcnow(),
            event_type,
            branch_id,
            actor_role,
            json.dumps(payload or {}, ensure_ascii=False),
        ),
    ).lastrowid


def state(db: sqlite3.Connection) -> dict:
    return decode_row(db.execute("SELECT * FROM run_state WHERE id=1").fetchone())
