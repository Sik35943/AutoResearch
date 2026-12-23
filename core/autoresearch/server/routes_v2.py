"""AutoResearch V2 control plane and observability endpoints (strictly under /v2/...)."""

from contextlib import closing

from fastapi import APIRouter, HTTPException, Query, Request
from filelock import FileLock
from pydantic import Field

from ..engine.acceptance import compute_four_axis_status, evaluate_acceptance
from ..engine.delivery import latency_metrics
from ..engine.evidence import open_challenge
from ..engine.resources import MachineLedger, accounting_boundary
from ..engine.scopes import handoff_scope, pause_scope, resume_scope
from ..models.common import Record
from ..models.v2 import ClaimChallengeRequest, OrchestrationMode, ScopeHandoffRequest
from ..storage.capsule import load_manifest, resolve_uri
from ..storage.db import connect, decode_row, emit, transaction, utcnow
from ..storage.migrations import backup_and_upgrade_capsule
from .routes_projects import resolve_project

router = APIRouter()


@router.get("/api/system/v2/ledger")
def machine_ledger_status():
    """Return recoverable cross-project machine reservation ledger status (§16.4, V07)."""
    try:
        ledger = MachineLedger()
        recovered = ledger.recover_all()
        return {
            "ledger_path": str(ledger.path),
            **recovered,
        }
    except Exception as exc:
        raise HTTPException(500, str(exc)) from exc


@router.get("/api/projects/{project_id}/v2/overview")
def v2_overview(project_id: str):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        manifest = load_manifest(root)
        arch = manifest.execution.architecture
        four_axis = compute_four_axis_status(db, manifest)
        latency = latency_metrics(db)
        boundary = accounting_boundary(bool(arch.machine_hard_cap))
        counts = {
            "scopes": db.execute("SELECT count(*) FROM scopes").fetchone()[0],
            "active_scopes": db.execute(
                "SELECT count(*) FROM scopes WHERE status='ACTIVE'"
            ).fetchone()[0],
            "tasks": db.execute("SELECT count(*) FROM tasks").fetchone()[0],
            "ready_tasks": db.execute(
                "SELECT count(*) FROM tasks WHERE status='READY'"
            ).fetchone()[0],
            "waiting_tasks": db.execute(
                "SELECT count(*) FROM tasks WHERE status='WAITING'"
            ).fetchone()[0],
            "pending_inbox": db.execute(
                "SELECT count(*) FROM inbox_items WHERE status IN ('PENDING','READ')"
            ).fetchone()[0],
            "claims": db.execute("SELECT count(*) FROM claim_revisions").fetchone()[0],
            "open_critical_challenges": db.execute(
                "SELECT count(*) FROM claim_challenges WHERE status='OPEN' AND severity='CRITICAL'"
            ).fetchone()[0],
            "search_jobs": db.execute("SELECT count(*) FROM search_jobs").fetchone()[0],
            "verification_jobs": db.execute("SELECT count(*) FROM verification_jobs").fetchone()[0],
            "decisions": db.execute("SELECT count(*) FROM decisions").fetchone()[0],
            "revoked_sessions": db.execute(
                "SELECT count(*) FROM checkpoints WHERE key GLOB 'revoked_sessions:*'"
            ).fetchone()[0],
        }
        return {
            "project_id": project_id,
            "schema_version": manifest.schema_version,
            "architecture": arch.model_dump(mode="json"),
            "four_axis": four_axis,
            "accounting_boundary": boundary,
            "latency": latency,
            "counts": counts,
        }


@router.get("/api/projects/{project_id}/v2/scopes")
def v2_scopes(project_id: str):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        scopes = [decode_row(r) for r in db.execute("SELECT * FROM scopes ORDER BY depth, scope_id")]
        for scope in scopes:
            sid = scope["scope_id"]
            scope["unread_inbox"] = db.execute(
                "SELECT count(*) FROM inbox_items WHERE scope_id=? AND status='PENDING'", (sid,)
            ).fetchone()[0]
            scope["pending_inbox"] = db.execute(
                "SELECT count(*) FROM inbox_items WHERE scope_id=? AND status IN ('PENDING','READ')",
                (sid,),
            ).fetchone()[0]
            scope["tasks"] = [
                decode_row(r)
                for r in db.execute(
                    "SELECT task_id, branch_id, task_kind, status, priority, question FROM tasks WHERE owner_scope_id=? ORDER BY created_at DESC LIMIT 20",
                    (sid,),
                )
            ]
            scope["waiting_dependencies"] = [
                decode_row(r)
                for r in db.execute(
                    "SELECT id, task_id, mode, target_kind, target_id, status FROM execution_dependencies WHERE scope_id=? AND status='WAITING' ORDER BY created_at DESC",
                    (sid,),
                )
            ]
        return {"scopes": scopes}


@router.get("/api/projects/{project_id}/v2/inbox")
def v2_inbox(
    project_id: str,
    scope_id: str | None = None,
    status: str | None = None,
    limit: int = Query(50, ge=1, le=200),
):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        clauses = []
        args: list = []
        if scope_id:
            clauses.append("scope_id=?")
            args.append(scope_id)
        if status:
            clauses.append("status=?")
            args.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = [
            decode_row(r)
            for r in db.execute(
                f"SELECT * FROM inbox_items {where} ORDER BY id DESC LIMIT ?",
                (*args, limit),
            )
        ]
        return {"items": rows, "latency": latency_metrics(db)}


@router.get("/api/projects/{project_id}/v2/claims")
def v2_claims(project_id: str):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        claims = [
            decode_row(r)
            for r in db.execute(
                "SELECT * FROM claim_revisions ORDER BY claim_id, revision DESC"
            )
        ]
        supports = [
            decode_row(r)
            for r in db.execute("SELECT * FROM claim_supports ORDER BY claim_id, claim_revision, support_id")
        ]
        challenges = [
            decode_row(r)
            for r in db.execute("SELECT * FROM claim_challenges ORDER BY created_at DESC")
        ]
        revoked = [
            {"branch_id": r["key"].split(":", 1)[1], "sessions": r["value"]}
            for r in db.execute("SELECT key, value FROM checkpoints WHERE key GLOB 'revoked_sessions:*'")
        ]
        return {
            "claims": claims,
            "supports": supports,
            "challenges": challenges,
            "revoked_sessions": revoked,
        }


@router.get("/api/projects/{project_id}/v2/search-jobs")
def v2_search_jobs(project_id: str):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        jobs = [
            decode_row(r)
            for r in db.execute("SELECT * FROM search_jobs ORDER BY created_at DESC LIMIT 100")
        ]
        for job in jobs:
            job["subscribers"] = [
                dict(r)
                for r in db.execute(
                    "SELECT scope_id, task_id, status FROM search_subscribers WHERE job_id=?",
                    (job["job_id"],),
                )
            ]
        return {"jobs": jobs}


@router.get("/api/projects/{project_id}/v2/eval-history")
def v2_eval_history(project_id: str):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        datasets = [
            decode_row(r) for r in db.execute("SELECT * FROM eval_datasets ORDER BY dataset_id")
        ]
        accesses = [
            decode_row(r)
            for r in db.execute("SELECT * FROM eval_access_log ORDER BY id DESC LIMIT 200")
        ]
        return {"datasets": datasets, "accesses": accesses}


@router.get("/api/projects/{project_id}/v2/acceptance")
def v2_acceptance(project_id: str):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        manifest = load_manifest(root)
        return {
            "evaluation": evaluate_acceptance(db),
            "four_axis": compute_four_axis_status(db, manifest),
        }


@router.get("/api/projects/{project_id}/v2/decisions")
def v2_decisions(project_id: str, limit: int = Query(50, ge=1, le=200)):
    root = resolve_project(project_id)
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        decisions = [
            decode_row(r)
            for r in db.execute(
                "SELECT * FROM decisions ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        ]
        hints = [
            decode_row(r)
            for r in db.execute(
                "SELECT * FROM cross_direction_matches ORDER BY created_at DESC LIMIT 100"
            )
        ]
        return {"decisions": decisions, "cross_direction_hints": hints}


@router.post("/api/projects/{project_id}/v2/scopes/{scope_id}/pause")
def v2_pause_scope(project_id: str, scope_id: str, request: Request, reason: str = "operator"):
    root = resolve_project(project_id)
    job = request.app.state.jobs.get(project_id)
    if job and job[2] == "run" and not job[1].done():
        try:
            return job[0].pause_scope(scope_id, reason)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
    with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0), closing(connect(root)) as db, transaction(db):
        try:
            return pause_scope(db, scope_id, reason)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc


@router.post("/api/projects/{project_id}/v2/scopes/{scope_id}/resume")
def v2_resume_scope(project_id: str, scope_id: str, request: Request):
    root = resolve_project(project_id)
    job = request.app.state.jobs.get(project_id)
    if job and job[2] == "run" and not job[1].done():
        try:
            return job[0].resume_scope(scope_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
    with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0), closing(connect(root)) as db, transaction(db):
        try:
            return resume_scope(db, scope_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc


@router.post("/api/projects/{project_id}/v2/scopes/{scope_id}/handoff")
def v2_handoff_scope(project_id: str, scope_id: str, body: ScopeHandoffRequest, request: Request):
    root = resolve_project(project_id)
    job = request.app.state.jobs.get(project_id)
    if job and job[2] == "run" and job[0].active_context is not None:
        db = job[0].active_context.db
        with transaction(db):
            try:
                return handoff_scope(db, scope_id, body.new_owner, body.reason)
            except ValueError as exc:
                raise HTTPException(404, str(exc)) from exc
    with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0), closing(connect(root)) as db, transaction(db):
        try:
            return handoff_scope(db, scope_id, body.new_owner, body.reason)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc


@router.post("/api/projects/{project_id}/v2/tasks/{task_id}/cancel")
def v2_cancel_task(project_id: str, task_id: str, request: Request):
    root = resolve_project(project_id)
    job = request.app.state.jobs.get(project_id)
    if job and job[2] == "run" and not job[1].done():
        cancelled = job[0].cancel_task(task_id)
        return {"task_id": task_id, "cancelled": cancelled}
    with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0), closing(connect(root)) as db, transaction(db):
        cur = db.execute(
            """UPDATE tasks SET status='CANCELLED', updated_at=?
               WHERE task_id=? AND status IN ('READY','WAITING','LEASED','RUNNING','CANCEL_REQUESTED')""",
            (utcnow(), task_id),
        )
        emit(db, "TASK_CANCELLED", {"task_id": task_id})
        return {"task_id": task_id, "cancelled": bool(cur.rowcount)}


@router.post("/api/projects/{project_id}/v2/claims/{claim_id}/challenge")
def v2_challenge_claim(project_id: str, claim_id: str, body: ClaimChallengeRequest, request: Request):
    root = resolve_project(project_id)
    job = request.app.state.jobs.get(project_id)
    if job and job[2] == "run" and job[0].active_context is not None:
        db = job[0].active_context.db
        with transaction(db):
            try:
                return open_challenge(
                    db,
                    claim_id,
                    body.claim_revision,
                    body.challenger_ref,
                    body.quantifier_target,
                    body.witness,
                    body.severity,
                )
            except ValueError as exc:
                raise HTTPException(404, str(exc)) from exc
    with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0), closing(connect(root)) as db, transaction(db):
        try:
            return open_challenge(
                db,
                claim_id,
                body.claim_revision,
                body.challenger_ref,
                body.quantifier_target,
                body.witness,
                body.severity,
            )
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc


class MigrateRequest(Record):
    target_mode: OrchestrationMode = Field(default="v2_hierarchical")


@router.post("/api/projects/{project_id}/v2/migrate")
def v2_migrate_project(project_id: str, body: MigrateRequest):
    root = resolve_project(project_id)
    if body.target_mode not in ("v2_hierarchical", "v2_planner"):
        raise HTTPException(422, "target_mode must be v2_hierarchical or v2_planner")
    try:
        return backup_and_upgrade_capsule(root, target_mode=body.target_mode)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
