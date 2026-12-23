"""Safe V1 -> V2 capsule database migration and verified backup-before-upgrade helper (§21.2)."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from filelock import FileLock
from yaml import YAMLError

from .db import connect, emit, transaction, utcnow

SCHEMA_V2 = Path(__file__).with_name("schema_v2.sql")
GLOBAL_SCOPE_ID = "S-GLOBAL"


def load_v2_schema_sql() -> str:
    return SCHEMA_V2.read_text(encoding="utf8")


def execute_v2_schema(db: sqlite3.Connection) -> None:
    """Execute schema_v2.sql via db.execute (no implicit COMMIT from executescript)."""
    raw = load_v2_schema_sql()
    cleaned = "\n".join(
        line for line in raw.splitlines() if not line.lstrip().startswith("--")
    )
    # schema_v2.sql contains no triggers/procedures with embedded semicolons.
    for chunk in cleaned.split(";"):
        stmt = chunk.strip()
        if stmt:
            db.execute(stmt)


def _ensure_global_scope(db: sqlite3.Connection, mandate: dict | None = None) -> None:
    now = utcnow()
    db.execute(
        """INSERT OR IGNORE INTO scopes(
            scope_id, parent_scope_id, root_branch_id, depth, owner_epoch, mandate_version,
            mandate_json, status, weight, created_at, updated_at
        ) VALUES(?, NULL, NULL, 0, 1, 1, ?, 'ACTIVE', 1.0, ?, ?)""",
        (GLOBAL_SCOPE_ID, json.dumps(mandate or {}, ensure_ascii=False), now, now),
    )


def _sync_acceptance_from_manifest(db: sqlite3.Connection, root: Path) -> None:
    from .capsule import load_manifest

    manifest_path = root / "manifest.yaml"
    if not manifest_path.is_file():
        return
    try:
        manifest = load_manifest(root)
    except (OSError, ValueError, YAMLError):
        return
    now = utcnow()
    for idx, criterion in enumerate(manifest.problem.success_criteria, 1):
        text = criterion.strip()
        if not text:
            continue
        item_id = f"G{idx}"
        db.execute(
            """INSERT OR IGNORE INTO acceptance_items(
                item_id, version, original_text, task_namespace, status, created_at, updated_at
            ) VALUES(?, 1, ?, 'main', 'UNEVALUATED', ?, ?)""",
            (item_id, text, now, now),
        )


def ensure_v2_bootstrap(db: sqlite3.Connection, root: Path) -> None:
    """Idempotently ensure S-GLOBAL and manifest-backed acceptance items exist."""
    _ensure_global_scope(db)
    _sync_acceptance_from_manifest(db, root)


def _map_branch_status_to_task_status(status: str) -> str:
    return {
        "PENDING": "READY",
        "ACTIVE": "READY",
        "INTERRUPTED": "READY",
        "HIBERNATED": "WAITING",
        "BLOCKED": "WAITING",
        "SOLVED": "CLOSED",
        "VERIFIED": "CLOSED",
        "PRUNED": "CANCELLED",
    }.get(status, "READY")


def migrate_v1_to_v2(db: sqlite3.Connection, root: Path) -> dict:
    """Upgrade a user_version=1 database to user_version=2 inside an active transaction."""
    execute_v2_schema(db)
    now = utcnow()
    _ensure_global_scope(db)

    # Record legacy event watermark so historical logs never flood V2 inbox (§21.2).
    max_seq_row = db.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()
    last_legacy_seq = int(max_seq_row[0]) if max_seq_row else 0

    # Migrate branches -> tasks without altering branches.status or claiming true/false.
    branches = db.execute("SELECT * FROM branches ORDER BY rowid").fetchall()
    for row in branches:
        bid = row["id"]
        task_id = f"T-{bid}"
        task_status = _map_branch_status_to_task_status(row["status"])
        db.execute(
            """INSERT OR IGNORE INTO tasks(
                task_id, branch_id, owner_scope_id, requested_by, task_kind, task_version,
                status, experiment_id, replicate_id, purpose, question, task_namespace,
                priority, created_at, updated_at
            ) VALUES(?, ?, ?, ?, ?, 1, ?, ?, 'rep-1', 'legacy', ?, 'main', ?, ?, ?)""",
            (
                task_id,
                bid,
                GLOBAL_SCOPE_ID,
                GLOBAL_SCOPE_ID,
                row["epistemic_move"],
                task_status,
                f"EXP-{bid}",
                row["hypothesis"],
                float(row["priority_score"]),
                row["created_at"],
                row["updated_at"],
            ),
        )

    # Migrate blackboard_cards -> claim_revisions (marked v1-legacy; never fabricate env fields).
    cards = db.execute("SELECT * FROM blackboard_cards ORDER BY rowid").fetchall()
    for row in cards:
        cid = row["id"]
        tier = row["tier"]
        vstat = row["verification_status"]
        if tier == "L2" and vstat == "CRITIC_APPROVED":
            validity = "VALID"
        elif tier == "L_NEG" or vstat == "INVALIDATED":
            validity = "RETRACTED"
        else:
            validity = "UNVERIFIED"
        try:
            assumptions = json.loads(row["assumptions_json"]) if row["assumptions_json"] else []
        except ValueError:
            assumptions = []
        scope_conds = list(assumptions)
        if row["scope_boundary"]:
            scope_conds.append(row["scope_boundary"])
        try:
            ev = (
                json.loads(row["verification_evidence_json"])
                if row["verification_evidence_json"]
                else {}
            )
        except ValueError:
            ev = {}
        bundle = {
            "script_uri": row["repro_script_uri"],
            "script_sha256": (ev.get("sandbox") or {}).get("script_sha256")
            if isinstance(ev, dict)
            else None,
            "missing_fields": ["env_fingerprint", "dependency_versions", "hardware_summary"],
        }
        db.execute(
            """INSERT OR IGNORE INTO claim_revisions(
                claim_id, revision, card_id, claim_type, statement, scope_conditions_json,
                evidence_bundle_json, verification_rule_version, validity_status, validity_epoch,
                task_namespace, created_at, updated_at
            ) VALUES(?, 1, ?, ?, ?, ?, ?, 'v1-legacy', ?, 1, 'main', ?, ?)""",
            (
                cid,
                cid,
                row["card_type"],
                row["statement"],
                json.dumps(scope_conds, ensure_ascii=False),
                json.dumps(bundle, ensure_ascii=False),
                validity,
                row["created_at"],
                row["updated_at"],
            ),
        )

    # Migrate USES/EXTENDS card dependencies -> conjunctive support paths.
    deps = db.execute(
        """SELECT card_id, group_concat(depends_on_id, '||') AS premises
           FROM card_dependencies
           WHERE relation IN ('USES', 'EXTENDS')
           GROUP BY card_id"""
    ).fetchall()
    for row in deps:
        cid = row["card_id"]
        premises = [p for p in (row["premises"] or "").split("||") if p]
        if premises:
            db.execute(
                """INSERT OR IGNORE INTO claim_supports(
                    support_id, claim_id, claim_revision, premise_refs_json,
                    source_group_id, shared_calibration_refs_json, status, created_at, updated_at
                ) VALUES(?, ?, 1, ?, 'legacy', '[]', 'ACTIVE', ?, ?)""",
                (
                    f"SUP-{cid}-legacy",
                    cid,
                    json.dumps(premises, ensure_ascii=False),
                    now,
                    now,
                ),
            )

    _sync_acceptance_from_manifest(db, root)

    meta = {
        "from_version": 1,
        "to_version": 2,
        "migrated_at": now,
        "last_legacy_event_seq": last_legacy_seq,
        "migrated_branches": len(branches),
        "migrated_claims": len(cards),
    }
    db.execute(
        "INSERT OR REPLACE INTO checkpoints(key, value) VALUES('v2_migration', ?)",
        (json.dumps(meta, ensure_ascii=False),),
    )
    db.execute("PRAGMA user_version = 2")
    return meta


def backup_and_upgrade_capsule(
    root: Path,
    target_mode: str = "v2_hierarchical",
    backup_path: Path | None = None,
) -> dict:
    """Create a verified pre-migration capsule backup, then upgrade manifest and DB safely to V2 (§21.2)."""
    from ..models.v2 import ArchitectureConfig
    from .capsule import load_manifest, manifest_bytes, resolve_uri, to_uri
    from .db import stage_write

    if target_mode not in ("v2_hierarchical", "v2_planner"):
        raise ValueError(f"Invalid target mode: {target_mode}")
    root = Path(root).resolve()

    if backup_path is None:
        stamp = utcnow().replace(":", "").replace("-", "").replace(".", "")
        backup_path = root.parent / f"{root.stem}.v1-backup-{stamp}.zip"
    backup_path = Path(backup_path).resolve()
    if backup_path.is_relative_to(root) or backup_path.suffix.lower() != ".zip":
        raise ValueError("backup must be a .zip outside the capsule")

    # Hold one exclusive lock across pre-upgrade backup and atomic migration so
    # the backup captures the true pre-migration V1 state before connect() upgrades it.
    with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0):
        with closing(sqlite3.connect(root / "state.sqlite", isolation_level=None, timeout=10)) as raw:
            raw.row_factory = sqlite3.Row
            if raw.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("invalid capsule database")
            from_version = raw.execute("PRAGMA user_version").fetchone()[0]
            row = raw.execute("SELECT value FROM checkpoints WHERE key='inflight'").fetchone()
            if row:
                inflight = json.loads(row[0])
                if inflight.get("kind") == "review":
                    raise ValueError(
                        "Cannot migrate while a V1 synchronous review is in flight; finish or abort it first."
                    )
            if raw.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise RuntimeError("checkpoint busy")

        with ZipFile(backup_path, "x", compression=ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob("*")):
                if path.name in {".lock", "state.sqlite-shm", "state.sqlite-wal", ".git"} or (
                    path.name.startswith(".ar-tmp-") or ".git" in path.relative_to(root).parts
                ):
                    continue
                to_uri(root, path)
                archive.write(path, path.relative_to(root.parent).as_posix())
        with ZipFile(backup_path) as check:
            if check.testzip() is not None:
                raise RuntimeError("backup archive integrity check failed")

        # connect() automatically runs migrate_v1_to_v2 inside BEGIN IMMEDIATE if v1.
        with closing(connect(root)) as db, transaction(db):
            manifest = load_manifest(root)
            manifest.schema_version = 2
            manifest.execution.architecture = ArchitectureConfig(
                **{**manifest.execution.architecture.model_dump(), "mode": target_mode}
            )
            stage_write(db, root / "manifest.yaml", manifest_bytes(manifest))
            ensure_v2_bootstrap(db, root)
            branches_count = db.execute("SELECT count(*) FROM branches").fetchone()[0]
            claims_count = db.execute("SELECT count(*) FROM claim_revisions").fetchone()[0]
            payload = {
                "backup_path": str(backup_path),
                "from_version": from_version,
                "to_version": 2,
                "mode": target_mode,
                "migrated_branches": branches_count,
                "migrated_claims": claims_count,
            }
            emit(db, "CAPSULE_MIGRATED_V2", payload)
            return payload
