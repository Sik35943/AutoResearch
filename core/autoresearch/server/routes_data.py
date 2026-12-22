"""Read a single capsule per request. Untrusted filenames never select a project."""

import hashlib
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from filelock import FileLock, Timeout

from ..engine.guardrails import get_checkpoint
from ..engine.literature import batches
from ..engine.progress import branch_actions
from ..engine.runner import budget_completed
from ..models.tree import BranchNode
from ..storage.capsule import load_manifest, resolve_uri, to_uri
from ..storage.db import connect, decode_row, state
from .activity import history
from .routes_projects import resolve_project

router = APIRouter(prefix="/api/projects/{project_id}")
_ARTIFACTS = {".pdf", ".tex", ".bib", ".zip"}
_MIME = {
    ".tex": "text/plain",
    ".bib": "text/plain",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".zip": "application/zip",
}


def _elapsed(db, run: dict) -> float:
    elapsed = float(get_checkpoint(db, "elapsed", 0.0))
    if run["status"] in {"INITIALIZING", "RUNNING", "PAUSING"}:
        # A graceful pause request changes updated_at mid-step. Time starts from
        # the last saved budget or resume, not the most recent state mutation.
        row = db.execute(
            """SELECT timestamp FROM events WHERE event_type IN
               ('RUN_STARTED','RUN_RESUMED','STEP_COMMITTED','AXIOM_INIT','AGENT_CHECKPOINT')
               ORDER BY seq DESC LIMIT 1"""
        ).fetchone()
        stamp = datetime.fromisoformat(row[0] if row else run["updated_at"])
        elapsed += max(0, (datetime.now(UTC) - stamp).total_seconds())
    return elapsed


@router.get("/tree")
def tree(project_id: str):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        run = state(db)
        run["pause_reason"] = get_checkpoint(db, "pause_reason")
        if run["status"] == "COMPLETED" and budget_completed(db):
            run["status"] = "PAUSED"
            run["pause_reason"] = "budget"
        run["next_action"] = get_checkpoint(db, "next_action")
        run["branch_actions"] = branch_actions(db)
        if not run["next_action"] and run["branch_actions"]:
            run["next_action"] = run["branch_actions"][0]
        if get_checkpoint(db, "manuscript_pending"):
            run["next_action"] = {"role": "manuscript", "branch_id": None}
        run["quota_remaining"] = get_checkpoint(db, "quota_remaining")
        run["quota_backend"] = get_checkpoint(db, "quota_backend")
        run["limits"] = load_manifest(root).execution.model_dump(
            include={
                "max_iterations",
                "max_wall_hours",
                "codex_reserve_percent",
                "agy_reserve_percent",
                "branch_timeout_seconds",
                "cli_timeout_mode",
            }
        )
        # A copied or abruptly stopped runner may have left an active marker.
        # Expose recovery to the UI without modifying the durable checkpoint.
        if run["status"] in {"INITIALIZING", "RUNNING", "PAUSING"}:
            try:
                with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0):
                    run["status"] = "PAUSED"
                    run["active_branch_ids"] = []
            except Timeout:
                pass
        run["elapsed_seconds"] = _elapsed(db, run)
        nodes = [decode_row(row) for row in db.execute("SELECT * FROM branches ORDER BY rowid")]
        if run["status"] == "PAUSED":
            for node in nodes:
                if node["status"] == "ACTIVE":
                    node["status"] = "INTERRUPTED"
        edges = [
            {"source": parent, "target": node["id"]}
            for node in nodes
            for parent in dict.fromkeys([node["parent_id"], *node["merged_from"]])
            if parent
        ]
        return {"nodes": nodes, "edges": edges, "run_state": run}


@router.get("/literature")
def literature(project_id: str, before: int | None = Query(None, gt=0, le=99_999_999)):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        rows = batches(db, limit=6, before=before)
        enabled = load_manifest(root).execution.enabled_tools
        return {
            "batches": rows[:5],
            "before": rows[4]["number"] if len(rows) > 5 else None,
            "online": enabled.exa_search,
            "local": enabled.local_references,
        }


@router.get("/activity")
def activity(
    project_id: str,
    before: int | None = Query(None, gt=0),
    limit: int = Query(40, ge=1, le=100),
    role: str | None = None,
):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        return history(db, load_manifest(root), limit, before, role)


@router.get("/branches/{branch_id}")
def inspect_branch(project_id: str, branch_id: str):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Unknown branch")
        node = BranchNode.model_validate(decode_row(row))
        logs = [
            decode_row(r)
            for r in db.execute("SELECT * FROM events WHERE branch_id=? ORDER BY seq", (branch_id,))
        ]
        # Blobs may be deduplicated across branches, retaining the first author's ID.
        blobs = {
            r["sha256"]: dict(r)
            for r in db.execute("SELECT * FROM blobs WHERE source_branch_id=?", (branch_id,))
        }
        for event in logs:
            if event["event_type"] == "BLOB_ADDED":
                digest = event["payload"].get("sha256")
                if digest and digest not in blobs:
                    blob = db.execute("SELECT * FROM blobs WHERE sha256=?", (digest,)).fetchone()
                    if blob:
                        blobs[digest] = dict(blob)

    def read(relative: str):
        path = resolve_uri(root, f"{node.workspace_uri}/{relative}")
        return path.read_text(encoding="utf8", errors="replace") if path.is_file() else ""

    scripts = []
    reports = []
    for event in reversed(logs):
        if event["event_type"] != "REPORT_WRITTEN":
            continue
        uri = event["payload"]["report_uri"]
        if not uri.startswith(node.workspace_uri + "/research/") or not uri.endswith("/report.md"):
            raise ValueError("Unexpected report URI")
        path = resolve_uri(root, uri)
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != event["payload"]["sha256"]:
            raise HTTPException(409, "Research report checksum mismatch")
        reports.append(
            {
                "timestamp": event["timestamp"],
                "role": event["actor_role"],
                "uri": uri,
                "content": raw.decode(),
            }
        )
    for source in sorted(resolve_uri(root, node.workspace_uri + "/scripts").glob("*")):
        if source.suffix.lower() in {".py", ".lean", ".smt2"} and source.is_file():
            scripts.append(
                {
                    "name": source.name,
                    "uri": to_uri(root, source),
                    "content": read(f"scripts/{source.name}"),
                }
            )
    return {
        "branch": node,
        "notes": read("notes.md"),
        "brief": read("brief.md"),
        "scripts": scripts,
        "reports": reports,
        "logs": logs,
        "blobs": list(blobs.values()),
    }


@router.get("/blackboard")
def blackboard(project_id: str):
    with closing(connect(resolve_project(project_id))) as db:
        db.execute("BEGIN")
        return {
            "cards": [
                decode_row(r) for r in db.execute("SELECT * FROM blackboard_cards ORDER BY rowid")
            ],
            "dependencies": [
                dict(r) for r in db.execute("SELECT * FROM card_dependencies ORDER BY rowid")
            ],
            "wants": [decode_row(r) for r in db.execute("SELECT * FROM want_items ORDER BY rowid")],
        }


def _file(path: Path, *, download: bool) -> FileResponse:
    if not path.is_file():
        raise HTTPException(404, "Missing capsule file")
    mime = _MIME.get(path.suffix.lower(), "application/octet-stream")
    if mime in {"application/octet-stream", "application/zip"}:
        download = True
    policy = "default-src 'none'; base-uri 'none'; form-action 'none'"
    if mime == "image/svg+xml":
        policy += "; sandbox; style-src 'unsafe-inline'; img-src data:"
    return FileResponse(
        path,
        media_type=mime,
        filename=path.name,
        content_disposition_type="attachment" if download else "inline",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": policy,
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/blobs/{sha256}")
def serve_blob(project_id: str, sha256: str, download: bool = False):
    root = resolve_project(project_id)
    if not re.fullmatch("[0-9a-f]{64}", sha256):
        raise HTTPException(404, "Unknown blob")
    with closing(connect(root)) as db:
        row = db.execute("SELECT blob_uri FROM blobs WHERE sha256=?", (sha256,)).fetchone()
    if not row or not re.fullmatch(rf"capsule://blobs/{sha256}\.[a-z0-9]{{1,16}}", row[0]):
        raise HTTPException(404, "Unknown blob")
    path = resolve_uri(root, row[0])
    if not path.is_file():
        raise HTTPException(404, "Missing blob")
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != sha256:
            raise HTTPException(409, "Blob checksum mismatch")
    return _file(path, download=download)


@router.get("/artifacts")
def artifacts(project_id: str):
    root = resolve_project(project_id)
    folder = resolve_uri(root, "capsule://artifacts")
    result = []
    for path in sorted(folder.rglob("*"), reverse=True):
        if path.suffix.lower() not in _ARTIFACTS or not path.is_file():
            continue
        relative = path.relative_to(folder).as_posix()
        uri = to_uri(root, path)
        result.append(
            {
                "name": path.name,
                "uri": uri,
                "url": f"/api/projects/{quote(project_id, safe='')}/artifacts/{quote(relative)}",
                "size": path.stat().st_size,
            }
        )
    return result


@router.get("/artifacts/{relative:path}")
def serve_artifact(project_id: str, relative: str, download: bool = False):
    root = resolve_project(project_id)
    try:
        path = resolve_uri(root, "capsule://artifacts/" + relative)
    except ValueError as exc:
        raise HTTPException(404, "Invalid artifact") from exc
    if path.suffix.lower() not in _ARTIFACTS:
        raise HTTPException(404, "Unknown artifact")
    return _file(path, download=download)


def read_events(root: Path, project_id: str, after: int, limit: int) -> list[dict]:
    # A project folder can be moved or replaced while a browser is connected.
    # Bind each snapshot to its original ID and never recreate a missing file.
    path = resolve_uri(root, "capsule://state.sqlite")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        created = db.execute(
            "SELECT * FROM events WHERE event_type='PROJECT_CREATED' ORDER BY seq LIMIT 1"
        ).fetchone()
        if created and decode_row(created)["payload"].get("project_id") != project_id:
            raise ValueError("Project identity changed")
        return [
            decode_row(r)
            for r in db.execute(
                "SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT ?", (after, limit)
            )
        ]


@router.get("/events")
def events(project_id: str, after: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=5000)):
    return read_events(resolve_project(project_id), project_id, after, limit)
