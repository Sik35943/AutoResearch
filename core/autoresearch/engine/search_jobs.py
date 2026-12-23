"""Decoupled background search jobs, independent subscribers, and cross-direction problem matching (§15, V11)."""

import hashlib
import json
import re
import sqlite3
from uuid import uuid4

from ..models.v2 import SearchJobSpec
from ..storage.db import decode_row, emit, utcnow
from ..storage.references import search_references
from ..tools.exa_search import exa_search
from .delivery import enqueue_inbox
from .dependencies import notify_target_resolved

ALLOWED_MATCH_TRIGGERS = {
    "indistinguishable_explanations",
    "critical_challenge",
    "reusable_method",
    "repeated_stall",
}


def compute_search_cache_key(
    project_id: str,
    allowed_sources: list[str],
    query: str,
    stance: str,
    freshness: str,
    index_version: str,
    excluded_paths: list[str] | tuple[str, ...] = (),
) -> str:
    norm_query = " ".join(query.casefold().split())
    payload = json.dumps(
        {
            "project_id": project_id,
            "sources": sorted(allowed_sources),
            "query": norm_query,
            "stance": stance,
            "freshness": freshness,
            "index_version": index_version,
            "excluded": sorted(excluded_paths),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf8")).hexdigest()[:32]


def request_search(
    db: sqlite3.Connection,
    *,
    project_id: str,
    scope_id: str,
    task_id: str | None,
    spec: SearchJobSpec,
    index_version: str = "v1",
) -> dict:
    """Create, join an in-flight search job, or return a valid cache hit (§15.1, §15.3)."""
    cache_key = compute_search_cache_key(
        project_id,
        list(spec.allowed_sources),
        spec.query,
        spec.stance,
        spec.freshness,
        index_version,
        spec.excluded_paths,
    )
    now = utcnow()

    # 1. Valid cache hit (skip when freshness == 'latest').
    if spec.freshness != "latest":
        cached = db.execute(
            """SELECT * FROM search_jobs
               WHERE cache_key=? AND status='COMPLETED'
               ORDER BY updated_at DESC LIMIT 1""",
            (cache_key,),
        ).fetchone()
        if cached:
            job = decode_row(cached)
            return {**job, "cache_hit": True, "joined_inflight": False}

    # 2. Join in-flight job with the same cache_key (single execution cost, independent subscribers).
    inflight = db.execute(
        """SELECT * FROM search_jobs
           WHERE cache_key=? AND status IN ('PENDING','RUNNING')
           ORDER BY created_at ASC LIMIT 1""",
        (cache_key,),
    ).fetchone()
    if inflight:
        job_id = inflight["job_id"]
        db.execute(
            """INSERT INTO search_subscribers(job_id, scope_id, task_id, status, created_at, updated_at)
               VALUES(?, ?, ?, 'ACTIVE', ?, ?)
               ON CONFLICT(job_id, scope_id) DO UPDATE SET
                   status='ACTIVE', task_id=COALESCE(excluded.task_id, task_id), updated_at=excluded.updated_at""",
            (job_id, scope_id, task_id, now, now),
        )
        row = db.execute("SELECT * FROM search_jobs WHERE job_id=?", (job_id,)).fetchone()
        return {**decode_row(row), "cache_hit": False, "joined_inflight": True}

    # 3. Create new search job.
    job_id = f"SRCH-{uuid4().hex[:10]}"
    db.execute(
        """INSERT INTO search_jobs(
            job_id, cache_key, query, spec_json, status, index_version, created_at, updated_at
        ) VALUES(?, ?, ?, ?, 'PENDING', ?, ?, ?)""",
        (
            job_id,
            cache_key,
            spec.query,
            spec.model_dump_json(),
            index_version,
            now,
            now,
        ),
    )
    db.execute(
        """INSERT INTO search_subscribers(job_id, scope_id, task_id, status, created_at, updated_at)
           VALUES(?, ?, ?, 'ACTIVE', ?, ?)""",
        (job_id, scope_id, task_id, now, now),
    )
    emit(
        db,
        "SEARCH_JOB_CREATED",
        {"job_id": job_id, "scope_id": scope_id, "query": spec.query, "stance": spec.stance},
    )
    row = db.execute("SELECT * FROM search_jobs WHERE job_id=?", (job_id,)).fetchone()
    return {**decode_row(row), "cache_hit": False, "joined_inflight": False}


def cancel_search_subscription(
    db: sqlite3.Connection, job_id: str, subscriber_scope_id: str
) -> dict:
    """Cancel only this subscriber. Upstream job cancels ONLY when zero ACTIVE subscribers remain (§15.3)."""
    now = utcnow()
    db.execute(
        """UPDATE search_subscribers SET status='CANCELLED', updated_at=?
           WHERE job_id=? AND scope_id=?""",
        (now, job_id, subscriber_scope_id),
    )
    remaining = db.execute(
        "SELECT count(*) FROM search_subscribers WHERE job_id=? AND status='ACTIVE'",
        (job_id,),
    ).fetchone()[0]
    upstream_cancelled = False
    if remaining == 0:
        cur = db.execute(
            """UPDATE search_jobs SET status='CANCELLED', updated_at=?
               WHERE job_id=? AND status IN ('PENDING','RUNNING')""",
            (now, job_id),
        )
        upstream_cancelled = bool(cur.rowcount)
    return {
        "job_id": job_id,
        "subscriber_scope_id": subscriber_scope_id,
        "remaining_active_subscribers": remaining,
        "upstream_cancelled": upstream_cancelled,
    }


async def execute_search_job(ctx, job_id: str) -> dict:
    """Execute one background search job outside write locks, never conflating unavailable/empty with refutation."""
    row = ctx.db.execute("SELECT * FROM search_jobs WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown search job: {job_id}")
    job = decode_row(row)
    if job["status"] == "CANCELLED":
        return job

    spec = SearchJobSpec.model_validate(job["spec"])
    enabled = ctx.manifest.execution.enabled_tools
    ctx.db.execute(
        "UPDATE search_jobs SET status='RUNNING', updated_at=? WHERE job_id=?",
        (utcnow(), job_id),
    )

    local_hits = []
    web_hits = []
    web_status = "disabled"
    any_source_available = False
    error_msg = None
    try:
        if "local" in spec.allowed_sources and enabled.local_references:
            any_source_available = True
            local_hits = search_references(ctx.db, spec.query, top_k=5)
        if "exa" in spec.allowed_sources and enabled.exa_search:
            res = await exa_search(spec.query, top_k=4, api_key_env=ctx.config.tools.exa_api_key_env)
            web_status = str(res.get("status", "unavailable"))
            if web_status not in ("unavailable", "disabled", "error"):
                any_source_available = True
            web_hits = res.get("results") or []
    except Exception as exc:  # noqa: BLE001 - search outage is NOT scientific refutation
        web_status = "error"
        error_msg = str(exc)[:400]

    sources = []
    for hit in local_hits:
        sources.append(
            {
                "origin": "local",
                "title": hit["filename"],
                "uri": hit["file_uri"],
                "section": hit.get("section_label", ""),
                "excerpt": hit["content"][:900],
            }
        )
    for hit in web_hits:
        excerpts = hit.get("highlights") or []
        sources.append(
            {
                "origin": "exa",
                "title": str(hit.get("title", ""))[:320],
                "uri": str(hit.get("url", "")),
                "section": "",
                "excerpt": str(excerpts[0])[:900] if excerpts else "",
            }
        )

    # Distinguish source unavailability/error from "zero matches found".
    if not sources and not any_source_available:
        final_status = "FAILED" if web_status == "error" else "UNAVAILABLE"
    elif web_status == "error" and not sources:
        final_status = "FAILED"
    else:
        final_status = "COMPLETED"

    now = utcnow()
    # Keep CANCELLED if last subscriber unsubscribed mid-flight.
    cur = ctx.db.execute(
        """UPDATE search_jobs
           SET status=?, sources_json=?, error_message=?, updated_at=?
           WHERE job_id=? AND status='RUNNING'""",
        (final_status, json.dumps(sources, ensure_ascii=False), error_msg, now, job_id),
    )
    if cur.rowcount == 0:
        updated = ctx.db.execute("SELECT * FROM search_jobs WHERE job_id=?", (job_id,)).fetchone()
        return decode_row(updated)

    seq = emit(
        ctx.db,
        "SEARCH_JOB_COMPLETED",
        {
            "job_id": job_id,
            "query": spec.query,
            "status": final_status,
            "source_count": len(sources),
            "web_status": web_status,
            "refutes_claim": False,  # Search failure/empty NEVER refutes a claim (§15.1).
        },
    )
    active_subs = ctx.db.execute(
        "SELECT scope_id FROM search_subscribers WHERE job_id=? AND status='ACTIVE'",
        (job_id,),
    ).fetchall()
    for sub in active_subs:
        enqueue_inbox(
            ctx.db,
            sub["scope_id"],
            seq,
            "SEARCH_COMPLETED",
            "NORMAL",
            {
                "job_id": job_id,
                "query": spec.query,
                "status": final_status,
                "source_count": len(sources),
                "web_status": web_status,
                "refutes_claim": False,
            },
        )
    notify_target_resolved(
        ctx.db,
        "search_job",
        job_id,
        "SATISFIED" if final_status == "COMPLETED" else "FAILED",
        ref=job_id,
    )
    updated = ctx.db.execute("SELECT * FROM search_jobs WHERE job_id=?", (job_id,)).fetchone()
    return decode_row(updated)


# ---------------------------------------------------------------------------
# Cross-Direction Problem Matching (advisory only, never hard waits — §15.2, V11)
# ---------------------------------------------------------------------------


def _terms(text: str) -> set[str]:
    result = set()
    for part in re.findall(r"[a-zA-Z0-9_]{3,}|[\u3400-\u9fff]{2,}", text or ""):
        if part.isascii():
            result.add(part.casefold())
        else:
            result.update(part[i : i + 2] for i in range(len(part) - 1))
    return result


def match_cross_direction(
    db: sqlite3.Connection,
    *,
    source_event_id: int,
    source_scope_id: str,
    source_evidence_ref: str,
    trigger_kind: str,
    public_problem_card: dict,
    max_per_version: int = 2,
) -> list[dict]:
    """Deliver at most max_per_version unsolicited advisory hints per target scope problem version (V11).

    Never creates hard execution waits, never exposes private draft fields, and skips reciprocal loops.
    """
    if trigger_kind not in ALLOWED_MATCH_TRIGGERS:
        raise ValueError(f"Unsupported cross-direction trigger_kind: {trigger_kind}")

    # Strip any private fields before matching or delivering.
    public_text = " ".join(
        str(public_problem_card.get(k, ""))
        for k in ("subject", "observable", "conditions", "missing_info", "distinguishing_experiment")
    )
    source_terms = _terms(public_text)
    if not source_terms:
        return []
    source_conds = set(public_problem_card.get("scope_conditions") or [])
    now = utcnow()

    delivered = []
    truncated = 0
    candidate_scopes = [
        decode_row(r)
        for r in db.execute(
            "SELECT * FROM scopes WHERE status='ACTIVE' AND scope_id != ? AND depth > 0 ORDER BY scope_id",
            (source_scope_id,),
        )
    ]
    for target in candidate_scopes:
        tid = target["scope_id"]
        tver = int(target["mandate_version"])

        # Anti-loop & duplicate check: skip if same evidence already sent OR reverse pair exists.
        if db.execute(
            """SELECT 1 FROM cross_direction_matches
               WHERE (source_evidence_ref=? AND target_scope_id=? AND target_problem_version=?)
                  OR (source_scope_id=? AND target_scope_id=? AND source_evidence_ref=?)""",
            (source_evidence_ref, tid, tver, tid, source_scope_id, source_evidence_ref),
        ).fetchone():
            continue

        # Check active mandate + open task questions + reopen conditions.
        target_tasks = db.execute(
            """SELECT question, reopen_when_json FROM tasks
               WHERE owner_scope_id=? AND status IN ('READY','RUNNING','WAITING','REPORTED')""",
            (tid,),
        ).fetchall()
        target_text = json.dumps(target.get("mandate") or {}, ensure_ascii=False)
        for t in target_tasks:
            target_text += " " + (t["question"] or "") + " " + (t["reopen_when_json"] or "")
        target_terms = _terms(target_text)
        overlap = sorted(source_terms & target_terms)
        if len(overlap) < 1:
            continue

        # Cap unsolicited hints per (target_scope_id, target_problem_version).
        already_sent = db.execute(
            """SELECT count(*) FROM cross_direction_matches
               WHERE target_scope_id=? AND target_problem_version=? AND status='SUGGESTED'""",
            (tid, tver),
        ).fetchone()[0]
        if already_sent >= max_per_version:
            truncated += 1
            continue

        target_conds = set((target.get("mandate") or {}).get("scope_conditions") or [])
        mismatched = sorted(source_conds ^ target_conds) if (source_conds and target_conds) else []
        match_id = f"XDM-{uuid4().hex[:10]}"
        why = f"Shared terms ({', '.join(overlap[:5])}) via {trigger_kind}"
        db.execute(
            """INSERT INTO cross_direction_matches(
                match_id, source_event_id, source_scope_id, target_scope_id,
                target_problem_version, source_evidence_ref, trigger_kind,
                why_relevant, mismatched_conditions_json, status, created_at, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'SUGGESTED', ?, ?)""",
            (
                match_id,
                int(source_event_id),
                source_scope_id,
                tid,
                tver,
                source_evidence_ref,
                trigger_kind,
                why,
                json.dumps(mismatched, ensure_ascii=False),
                now,
                now,
            ),
        )
        seq = emit(
            db,
            "CROSS_DIRECTION_HINT",
            {
                "match_id": match_id,
                "source_scope_id": source_scope_id,
                "target_scope_id": tid,
                "source_evidence_ref": source_evidence_ref,
                "trigger_kind": trigger_kind,
                "why_relevant": why,
                "mismatched_conditions": mismatched,
                "advisory_only": True,
            },
        )
        enqueue_inbox(
            db,
            tid,
            seq,
            "CROSS_DIRECTION_HINT",
            "LOW",  # Never blocks target scope or creates hard dependencies.
            {
                "match_id": match_id,
                "source_scope_id": source_scope_id,
                "source_evidence_ref": source_evidence_ref,
                "why_relevant": why,
                "mismatched_conditions": mismatched,
                "advisory_only": True,
            },
        )
        row = db.execute(
            "SELECT * FROM cross_direction_matches WHERE match_id=?", (match_id,)
        ).fetchone()
        delivered.append(decode_row(row))

    if truncated > 0:
        emit(
            db,
            "CROSS_DIRECTION_HINT_TRUNCATED",
            {"source_evidence_ref": source_evidence_ref, "truncated_count": truncated},
        )
    return delivered


def dispose_cross_direction_match(
    db: sqlite3.Connection, match_id: str, status: str, reason: str
) -> dict:
    if status not in ("IGNORED", "FOLLOWED_UP", "BOUND_DEP", "REJECTED"):
        raise ValueError(f"Invalid match disposition status: {status}")
    if not reason or not reason.strip():
        raise ValueError("Disposition requires a concise reason")
    now = utcnow()
    cur = db.execute(
        """UPDATE cross_direction_matches
           SET status=?, disposition_reason=?, updated_at=?
           WHERE match_id=?""",
        (status, reason.strip(), now, match_id),
    )
    if cur.rowcount == 0:
        raise ValueError(f"Unknown cross-direction match: {match_id}")
    row = db.execute(
        "SELECT * FROM cross_direction_matches WHERE match_id=?", (match_id,)
    ).fetchone()
    return decode_row(row)
