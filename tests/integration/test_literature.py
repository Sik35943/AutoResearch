"""Run through the scheduler with real SQLite/FTS and offline model/search fixtures."""

import asyncio
import json
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

from autoresearch.backends.mock import MockBackend
from autoresearch.config import register_project
from autoresearch.engine import literature, progress
from autoresearch.engine.guardrails import checkpoint, get_checkpoint
from autoresearch.engine.runner import Runner
from autoresearch.server.app import create_app
from autoresearch.storage.capsule import (
    create_capsule,
    load_manifest,
    manifest_bytes,
    pack_capsule,
    unpack_capsule,
)
from autoresearch.storage.db import connect, transaction

INIT = {
    "initial_axioms": [],
    "known_barriers": [],
    "hidden_assumptions": [],
    "branches": [
        {"title": name, "epistemic_move": "TOY_PROBE", "niche_tag": name, "hypothesis": name}
        for name in ("compactness", "distant")
    ],
}
NEXT = {"outcome": "CONTINUE", "summary_markdown": "continue"}
LOCAL = "The compactness result requires bounded noise."
FAKE = "A local test marker which should not reach other roles."
WEB = "The estimate breaks down for sparse measurements."


@pytest.fixture
def project(manifest, tmp_path, monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "never-expose-a-credential")
    # Legacy V1 orchestration regression test
    manifest.execution.architecture.mode = "v1_legacy"
    manifest.execution.enabled_tools.exa_search = False
    manifest.execution.max_iterations = 1
    manifest.model_policy = {
        "default": {"backend": "codex_cli", "model": "default-model"},
        "role_overrides": {
            "literature": {
                "model": "survey-model",
                "backend": "agy_cli",
                "reasoning_effort": "xhigh",
            }
        },
    }
    root = create_capsule(tmp_path / "research.arproj", manifest)
    (root / "references" / "textbook.md").write_text(
        "# Bounds\n" + LOCAL + "\n" + FAKE, encoding="utf8"
    )
    return root


def set_online(root):
    manifest = load_manifest(root)
    manifest.execution.enabled_tools.exa_search = True
    (root / "manifest.yaml").write_bytes(manifest_bytes(manifest))


def more(root):
    manifest = load_manifest(root)
    manifest.execution.max_iterations += 1
    (root / "manifest.yaml").write_bytes(manifest_bytes(manifest))


def reply(spec, req):
    data = json.loads(req.prompt)
    if req.role == "literature":
        assert spec.model == "survey-model" and spec.reasoning_effort == "xhigh"
        assert req.sandbox_mode == "read-only" and not list(req.workdir.iterdir())
        assert "tool_call" not in req.output_schema["properties"]
        if data["step"] == "PLAN":
            assert FAKE not in req.prompt
            return {"queries": ["compactness", "compactness", "limits"]}
        return {
            "findings": [
                {
                    "source_id": s["source_id"],
                    "kind": "barrier",
                    "quote": LOCAL if s["origin"] == "local" else WEB,
                    "note": "Compactness needs extra assumptions.",
                }
                for s in data["sources"]
            ]
        }
    assert spec.model == "default-model"
    assert FAKE not in req.prompt
    if req.role == "director":
        return INIT
    return NEXT


@pytest.mark.parametrize("pausing", [False, True])
async def test_switch_stuck_literature_and_resume_only_pending_call(project, pausing):
    register_project(project)
    m = load_manifest(project)
    base = "/api/projects/" + m.project_id
    started, cancelled, resumed, release = (asyncio.Event() for _ in range(4))
    calls = []

    async def respond(spec, req):
        step = json.loads(req.prompt)["step"]
        calls.append((step, spec.model))
        if step != "SYNTHESIZE":
            return reply(spec, req)
        if spec.model == "survey-model":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        assert spec.model == "replacement" and spec.backend == "codex_cli"
        resumed.set()
        await release.wait()
        return {"findings": []}

    app = create_app(backend=MockBackend(respond))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        await api.post(base + "/run")
        await asyncio.wait_for(started.wait(), 5)
        if pausing:
            await api.post(base + "/pause")
        old = m.model_policy.model_dump(mode="json")
        new = {
            **old,
            "role_overrides": {
                "literature": {
                    "model": "replacement",
                    "backend": "codex_cli",
                    "reasoning_effort": "high",
                }
            },
        }
        result = await api.put(
            base + "/model-policy", json={"expected": old, "policy": new, "restart": True}
        )
        assert result.status_code == 200, result.text
        _, task, _ = app.state.jobs[m.project_id]
        try:
            await asyncio.wait_for(resumed.wait(), 5)
            assert cancelled.is_set()
        finally:
            release.set()
            await asyncio.wait_for(task, 6)
    assert calls == [
        ("PLAN", "survey-model"),
        ("SYNTHESIZE", "survey-model"),
        ("SYNTHESIZE", "replacement"),
        ("AXIOM_INIT", "default-model"),
        ("EXPLORE", "default-model"),
    ]
    with closing(connect(project)) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE event_type='LITERATURE_SEARCHED'"
            ).fetchone()[0]
            == 2
        )
        assert get_checkpoint(db, "literature_batch_00000001")["pin"]["model"] == "replacement"


async def test_local_only_provenance_and_portability(project, monkeypatch, tmp_path):
    async def deny(*a, **kw):
        pytest.fail("No external searches allowed")

    monkeypatch.setattr(literature, "exa_search", deny)
    mock = MockBackend(reply)
    topic = load_manifest(project).problem
    result = await Runner(project, mock).run()
    assert result["iteration"] == 1, result
    assert [r.role for _, r in mock.calls] == ["literature", "literature", "director", "explorer"]
    assert load_manifest(project).problem == topic
    data = json.loads(mock.calls[2][1].prompt)
    assert len(data["literature_leads"]) == 1 and "barrier_search" not in data
    assert len(json.loads(mock.calls[-1][1].prompt)["literature_leads"]) == 1
    copied = unpack_capsule(pack_capsule(project, tmp_path / "portable.zip"), tmp_path / "other")
    saved = json.loads((copied / "artifacts/literature/survey-00001.json").read_bytes())
    assert saved["sources"][0]["uri"] == "capsule://references/textbook.md"
    assert saved["sources"][0]["section"] == "Bounds"
    assert saved["findings"][0]["quote"] == LOCAL
    with closing(connect(copied)) as db:
        assert literature.batches(db) == [saved]
        assert not db.execute("SELECT 1 FROM blackboard_cards").fetchone()
    register_project(copied)
    with TestClient(create_app()) as client:
        url = "/api/projects/" + load_manifest(copied).project_id
        assert client.get(url + "/literature").json()["batches"] == [saved]
        assert client.get("/api/projects/other/literature").status_code == 404
        assert len(client.get(url + "/activity?role=literature").json()["items"]) == 2
    more(copied)
    assert (await Runner(copied, mock).resume())["iteration"] == 2
    assert len(mock.calls) == 5


async def test_updates_only_on_new_documents_or_new_gaps(project):
    def responses(spec, req):
        d = json.loads(req.prompt)
        if req.role == "explorer" and d["branch"]["id"] == "B-001":
            return {
                "outcome": "BLOCKED_NEEDS_WANT",
                "summary_markdown": "noise issue",
                "want_items": [{"title": "variance", "formal_gap": "need a bound"}],
            }
        return reply(spec, req)

    mock = MockBackend(responses)
    more(project)
    result = await Runner(project, mock).run()
    assert result["iteration"] == 2, result
    plans = [
        json.loads(req.prompt)
        for _, req in mock.calls
        if req.role == "literature" and json.loads(req.prompt)["step"] == "PLAN"
    ]
    assert len(plans) == 2 and plans[1]["new_gaps"][0]["title"] == "variance"
    (project / "references" / "new.txt").write_text(LOCAL, encoding="utf8")
    more(project)
    assert (await Runner(project, mock).resume())["iteration"] == 3
    with closing(connect(project)) as db:
        assert [s["reason"] for s in literature.batches(db)] == ["sources", "gap", "initial"]


async def test_web_dedup_and_pause_checkpoint(project, monkeypatch):
    set_online(project)
    searches = []

    async def search(q, **kwargs):
        assert FAKE not in q
        searches.append(q)
        if len(searches) == 1:
            Runner(project).pause()
        return {
            "available": True,
            "status": "ok",
            "results": [
                {"title": "Paper", "url": "https://example.org/paper#page=3", "highlights": [WEB]},
                {"title": "Link only", "url": "https://example.org/no-text", "highlights": []},
                {"title": "Bad", "url": "javascript:alert(1)", "highlights": [WEB]},
            ],
        }

    monkeypatch.setattr(literature, "exa_search", search)
    mock = MockBackend(reply)
    result = await Runner(project, mock).run()
    assert result["status"] == "PAUSED" and searches == ["compactness"]
    assert len(mock.calls) == 1
    with closing(connect(project)) as db:
        assert not literature.batches(db)
    result = await Runner(project, mock).resume()
    assert result["iteration"] == 1, result
    assert searches == ["compactness", "limits"]
    assert len(mock.calls) == 4
    with closing(connect(project)) as db:
        batch = literature.batches(db)[0]
        assert len(batch["sources"]) == 3 and len(batch["findings"]) == 2
        assert sum(s["uri"] == "https://example.org/paper" for s in batch["sources"]) == 1


@pytest.mark.parametrize("bad", ["id", "quote"])
async def test_hallucinated_citations_never_enter_notes(project, bad):
    def fabricate(spec, req):
        answer = reply(spec, req)
        if "findings" in answer:
            answer["findings"][0]["source_id" if bad == "id" else "quote"] = "made up"
        return answer

    result = await Runner(project, MockBackend(fabricate)).run()
    assert (
        result["status"] == "PAUSED_ON_ERROR" and result["last_error_code"] == "schema_violation"
    ), result
    with closing(connect(project)) as db:
        assert not literature.batches(db)
        assert not db.execute("SELECT 1 FROM branches").fetchone()
    mock = MockBackend(reply)
    resumed = await Runner(project, mock).resume()
    assert resumed["iteration"] == 1, resumed
    assert json.loads(mock.calls[0][1].prompt)["step"] == "SYNTHESIZE"


async def test_quota_before_literature_synthesis(project, monkeypatch):
    m = load_manifest(project)
    m.execution.agy_reserve_percent = 10
    (project / "manifest.yaml").write_bytes(manifest_bytes(m))
    windows = iter([88, 5, 75])

    async def sample(cfg, pin):
        assert pin.model == "survey-model"
        return next(windows)

    monkeypatch.setattr(progress, "subscription_remaining", sample)
    mock = MockBackend(reply)
    result = await Runner(project, mock).run()
    assert result["status"] == "PAUSED" and len(mock.calls) == 1
    with closing(connect(project)) as db:
        assert get_checkpoint(db, "pause_reason") == "quota_reserve"
        assert get_checkpoint(db, "next_action")["role"] == "literature"
    assert (await Runner(project, mock).resume())["iteration"] == 1


async def test_legacy_project_and_no_source_skip(tmp_path, manifest, monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    root = create_capsule(tmp_path / "legacy.arproj", manifest)
    m = load_manifest(root)
    m.execution.max_iterations = 1
    (root / "manifest.yaml").write_bytes(manifest_bytes(m))
    with closing(connect(root)) as db, transaction(db):
        pin = m.model_policy.model_dump(mode="json")
        pin["role_overrides"].pop("literature")
        checkpoint(db, "policy", pin)
        checkpoint(
            db,
            "inflight",
            {
                "kind": "init",
                "calls": [],
                "branch_id": None,
                "barriers": {"local_references": [], "barrier_search": None},
            },
        )
    mock = MockBackend([INIT, NEXT])
    report = await Runner(root, mock).resume()
    assert report["iteration"] == 1 and len(mock.calls) == 2, report
