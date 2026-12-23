"""Evidence-backed background work, independent from the project definition."""

import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field

from ..models.common import Record, Text
from ..storage.capsule import resolve_uri
from ..storage.db import emit, stage_write, transaction, utcnow
from ..storage.references import search_references
from ..tools.exa_credentials import resolve_exa_credential
from ..tools.exa_search import exa_search
from .guardrails import checkpoint, clean, get_checkpoint
from .progress import clear_step


class SearchPlan(Record):
    queries: list[Annotated[Text, Field(max_length=180)]] = Field(min_length=1, max_length=3)


class Finding(Record):
    source_id: Text
    kind: Literal["result", "barrier", "counterevidence"]
    quote: Text = Field(max_length=300)
    note: Text = Field(max_length=320)


class SurveyNotes(Record):
    findings: list[Finding] = Field(max_length=8)


def validate_reply(answer, data):
    """Only let grounded notes enter the checkpoint or reach the director."""
    if isinstance(answer, SearchPlan):
        if any(re.search(r"[\r\n@]|://|\\|^/|[A-Za-z]:/", q) for q in answer.queries):
            raise ValueError("Use public search terms without addresses or paths")
        return
    excerpts = {s["source_id"]: s["excerpts"] for s in data["sources"]}
    for item in answer.findings:
        if not any(item.quote in text for text in excerpts.get(item.source_id, [])):
            raise ValueError("Literature citation does not match a retrieved passage")


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _inputs(ctx):
    tools = ctx.manifest.execution.enabled_tools
    online = tools.exa_search and bool(resolve_exa_credential(ctx.config.tools.exa_api_key_env).key)
    documents = []
    if tools.local_references:
        documents = [
            dict(row)
            for row in ctx.db.execute(
                "SELECT id,sha256 FROM ref_documents WHERE id IN (SELECT doc_id FROM ref_chunks_fts) ORDER BY id"
            )
        ]
    return online, _hash(json.dumps(documents)) if documents else None


def _new_topics(db, previous):
    """Only unresolved new gaps and new obstructions trigger another search."""
    rows = db.execute(
        """
        SELECT seq, branch_id, w.title, w.formal_gap AS detail
        FROM events JOIN want_items w ON w.id=json_extract(payload_json,'$.want_id')
        WHERE event_type='WANT_CREATED' AND w.status='OPEN' AND seq>?
        UNION ALL
        SELECT seq, branch_id, c.title, c.statement AS detail
        FROM events JOIN blackboard_cards c ON c.id=json_extract(payload_json,'$.card_id')
        WHERE event_type='CARD_ADDED' AND c.tier='L_NEG' AND seq>?
        ORDER BY seq LIMIT 5""",
        (previous, previous),
    )
    return [
        {
            "seq": r["seq"],
            "branch_id": r["branch_id"],
            "title": r["title"][:180],
            "detail": r["detail"][:320],
        }
        for r in rows
    ]


def _collect(ctx, results):
    """Construct all bibliographic metadata from retrieval, never model output."""
    sources = {}

    def safe(value):
        return clean(str(value or ""), ctx.root, ctx.config).strip()

    for result in results:
        for hit in result["local"]:
            key = hit["file_uri"] + "#" + hit["section_label"] + "#" + _hash(hit["content"])
            sources.setdefault(
                key,
                {
                    "origin": "local",
                    "title": hit["filename"],
                    "uri": hit["file_uri"],
                    "section": safe(hit["section_label"]),
                    "excerpts": [safe(hit["content"])],
                    "date": None,
                },
            )
        for hit in result["web"]:
            url = hit["url"]
            try:
                parts = urlsplit(url)
                if (
                    parts.scheme not in {"http", "https"}
                    or not parts.hostname
                    or parts.username is not None
                    or "\\" in url
                    or any(char.isspace() for char in url)
                    or safe(url) != url
                ):
                    continue
            except ValueError:
                continue
            url = parts._replace(fragment="").geturl()
            source = sources.setdefault(
                url,
                {
                    "origin": "exa",
                    "title": safe(hit.get("title"))[:320] or url,
                    "uri": url,
                    "section": "",
                    "date": safe(hit.get("published_date"))[:32],
                    "excerpts": [],
                },
            )
            for raw in hit.get("highlights") or []:
                excerpt = safe(raw)[:900]
                if excerpt and excerpt not in source["excerpts"] and len(source["excerpts"]) < 2:
                    source["excerpts"].append(excerpt)
    return [{"source_id": "S" + _hash(key)[:16], **s} for key, s in sources.items()]


async def _search(ctx, work, query):
    enabled = ctx.manifest.execution.enabled_tools
    local = []
    if work["local"] and enabled.local_references:
        local = search_references(ctx.db, query, top_k=3)
    web = {"results": [], "status": "disabled"}
    if work.get("seed") and query.casefold() == work["title"].strip().casefold():
        web["status"] = "ok"
    elif work["online"] and enabled.exa_search:
        web = await exa_search(query, top_k=4, api_key_env=ctx.config.tools.exa_api_key_env)
    sources = _collect(ctx, [{"local": local, "web": web["results"]}])
    return {"query": query, "sources": sources, "status": web["status"]}


def _save_batch(ctx, budget, work, sources, findings):
    db = ctx.db
    when = utcnow()
    meta = get_checkpoint(db, "literature_state", {})
    number = meta.get("number", 0) + 1
    uri = f"capsule://artifacts/literature/survey-{number:05d}.json"
    queries = [{"query": s["query"], "web_status": s["status"]} for s in work["results"]]
    batch = {
        "number": number,
        "created_at": when,
        "uri": uri,
        "reason": work["reason"],
        "topics": work["topics"],
        "queries": queries,
        "sources": sources,
        "findings": findings,
        "pin": ctx.result_pins["literature"].model_dump(),
    }
    meta.update(
        number=number,
        online=work["online"],
        local=work["local"],
        last_seq=max([t["seq"] for t in work["topics"]], default=meta.get("last_seq", 0)),
    )
    with transaction(db):
        stage_write(
            db, resolve_uri(ctx.root, uri), json.dumps(batch, ensure_ascii=False, indent=2).encode()
        )
        checkpoint(db, f"literature_batch_{number:08d}", batch)
        checkpoint(db, "literature_state", meta)
        if findings:
            checkpoint(db, "reviewed", None)
        clear_step(db)
        budget.save()
        emit(
            db,
            "LITERATURE_UPDATED",
            {
                "number": number,
                "source_count": len(sources),
                "finding_count": len(findings),
                "uri": uri,
            },
            actor_role="literature",
        )


async def survey_if_due(ctx, budget):
    """Run a separately checkpointed job only at safe scheduling boundaries."""
    progress = ctx.progress
    db = ctx.db
    pending = get_checkpoint(db, "inflight")
    # A partial init/branch from older releases owns its saved work.
    if (
        pending
        and pending["kind"] != "literature"
        and (pending["kind"] != "init" or pending.get("research") or pending.get("calls"))
    ):
        return
    work = (pending or {}).get("survey")
    if work is None:
        online, local = _inputs(ctx)
        if not online and not local:
            return
        meta = get_checkpoint(db, "literature_state", {})
        topics = _new_topics(db, meta.get("last_seq", 0))
        if not meta:
            reason = "initial"
        elif topics:
            reason = "gap"
        elif local != meta["local"] or online != meta["online"]:
            reason = "sources"
        else:
            return
        work = {
            "online": online,
            "local": local,
            "topics": topics,
            "reason": reason,
            "results": [],
            "title": ctx.manifest.problem.title,
            "question": ctx.manifest.problem.statement,
            "recent_queries": list(
                dict.fromkeys(q["query"] for batch in batches(db, 3) for q in batch["queries"])
            ),
        }
        # A pre-upgrade initialization may already have completed the title
        # lookup. Retain that evidence without dispatching the same query twice.
        prior = (pending or {}).get("barriers", {})
        existing = (prior.get("barrier_search") or {}).get("results", []) if online else []
        if existing:
            work["seed"] = _collect(ctx, [{"local": [], "web": existing}])
    progress.check()
    progress.start("literature")
    progress.step["survey"] = work
    checkpoint(db, "inflight", progress.step)
    ctx.role = "literature"
    with TemporaryDirectory(prefix="ar-literature-") as folder:
        plan = await ctx.ask(
            "literature",
            {
                "step": "PLAN",
                "title": work["title"],
                "question": work["question"],
                "new_gaps": work["topics"],
                "recent_queries": work.get("recent_queries", []),
                "search_local": bool(work["local"]),
                "search_exa": work["online"],
            },
            SearchPlan,
            Path(folder),
        )
    queries = list(dict.fromkeys(q.strip() for q in plan.queries))
    for query in queries[len(work["results"]) :]:
        progress.check("literature")
        result = await _search(ctx, work, query)
        work["results"].append(result)
        with transaction(db):
            checkpoint(db, "inflight", progress.step)
            budget.save()
            emit(
                db,
                "LITERATURE_SEARCHED",
                {
                    "query": query,
                    "hits": len(result["sources"]),
                    "web_status": result["status"],
                },
                actor_role="literature",
            )
    combined = {s["source_id"]: s for s in work.get("seed", [])}
    for result in work["results"]:
        for source in result["sources"]:
            entry = combined.setdefault(source["source_id"], dict(source))
            entry["excerpts"] = list(dict.fromkeys(entry["excerpts"] + source["excerpts"]))[:2]
    sources = list(combined.values())
    evidence = [s for s in sources if s["excerpts"]]
    findings = []
    if evidence:
        with TemporaryDirectory(prefix="ar-literature-") as folder:
            notes = await ctx.ask(
                "literature",
                {
                    "step": "SYNTHESIZE",
                    "title": work["title"],
                    "new_gaps": work["topics"],
                    "sources": evidence,
                },
                SurveyNotes,
                Path(folder),
            )
        findings = [item.model_dump() for item in notes.findings]
    _save_batch(ctx, budget, work, sources, findings)


def batches(db, limit=10, before=None):
    ceiling = f"literature_batch_{before:08d}" if before else "literature_batch_~"
    return [
        json.loads(row[0])
        for row in db.execute(
            """SELECT value FROM checkpoints WHERE key GLOB 'literature_batch_[0-9]*'
           AND key<? ORDER BY key DESC LIMIT ?""",
            (ceiling, limit),
        )
    ]


def brief(db, branch=None, limit=5):
    """Bound context by relevance. Pass citations, never the full archive or an instruction list."""
    items = []
    seen = set()
    terms = set()
    if branch:
        for part in re.findall(
            r"[a-zA-Z0-9]{4,}|[\u3400-\u9fff]{2,}", branch["title"] + " " + branch["hypothesis"]
        ):
            if part.isascii():
                terms.add(part.casefold())
            else:
                terms.update(part[i : i + 2] for i in range(len(part) - 1))
    for batch in batches(db):
        focused = branch and any(t["branch_id"] == branch["id"] for t in batch["topics"])
        sources = {s["source_id"]: s for s in batch["sources"]}
        for finding in batch["findings"]:
            sid = finding["source_id"]
            if sid in seen or sid not in sources:
                continue
            source = sources[sid]
            score = 0
            if branch:
                text = (source["title"] + " " + finding["note"] + " " + finding["quote"]).casefold()
                score = sum(1 for term in terms if term in text)
                if focused:
                    score += 100
                if not score:
                    continue
            seen.add(sid)
            items.append(
                (
                    score,
                    {
                        "source_id": sid,
                        "kind": finding["kind"],
                        "note": finding["note"],
                        "title": source["title"][:160],
                        "uri": source["uri"],
                        "section": source["section"],
                    },
                )
            )
    return [item for _, item in sorted(items, key=lambda pair: -pair[0])[:limit]]
