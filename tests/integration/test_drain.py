"""Graceful stop at dispatch boundaries, never kill the running model."""

import asyncio
import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from autoresearch.backends.codex_models import _remaining
from autoresearch.backends.mock import MockBackend
from autoresearch.config import register_project
from autoresearch.engine import guardrails, progress
from autoresearch.engine.guardrails import get_checkpoint
from autoresearch.engine.runner import Runner
from autoresearch.server.app import create_app
from autoresearch.storage.capsule import (
    create_capsule,
    load_manifest,
    manifest_bytes,
    pack_capsule,
    unpack_capsule,
)
from autoresearch.storage.db import connect

INIT = {
    "initial_axioms": [],
    "known_barriers": [],
    "hidden_assumptions": [],
    "branches": [
        {"title": k, "niche_tag": k, "epistemic_move": "TOY_PROBE", "hypothesis": k} for k in "ABC"
    ],
}
CLAIM = {
    "outcome": "SUBMIT_CANDIDATE",
    "summary_markdown": "original draft",
    "candidate_cards": [
        {
            "tier": "L2",
            "card_type": "lemma",
            "title": "square",
            "statement": "two squared is four",
            "repro_script": "assert 2**2 == 4",
        }
    ],
}
VERDICT = {"verdict": "PROMOTE_L2", "reason": "finite check"}
NEXT = {"outcome": "CONTINUE", "summary_markdown": "next step"}


@pytest.fixture
def root(tmp_path, manifest):
    # Legacy V1 orchestration regression test
    manifest.execution.architecture.mode = "v1_legacy"
    manifest.execution.enabled_tools.exa_search = False
    manifest.execution.max_iterations = 1
    return create_capsule(tmp_path / "project.arproj", manifest)


def update(root, **limits):
    manifest = load_manifest(root)
    for k, v in limits.items():
        setattr(manifest.execution, k, v)
    (root / "manifest.yaml").write_bytes(manifest_bytes(manifest))


@pytest.mark.parametrize("stop", ["manual", "time"])
async def test_drain_then_move_and_resume(root, monkeypatch, tmp_path, stop):
    now = [0.0]
    monkeypatch.setattr(guardrails, "monotonic", lambda: now[0])
    update(root, max_wall_hours=1)
    started = asyncio.Event()
    finish = asyncio.Event()

    async def respond(spec, req):
        if req.role == "director":
            return INIT
        assert req.role == "explorer"
        started.set()
        await finish.wait()
        return CLAIM

    mock = MockBackend(respond)
    task = asyncio.create_task(Runner(root, mock).run())
    await asyncio.wait_for(started.wait(), 3)
    if stop == "manual":
        assert Runner(root).pause()["status"] == "PAUSING"
    else:
        now[0] = 3601
    assert not task.done()
    finish.set()
    result = await task
    assert result["status"] == "PAUSED" and result["iteration"] == 0
    assert len(mock.calls) == 2
    with closing(connect(root)) as db:
        assert get_checkpoint(db, "pause_reason") == ("requested" if stop == "manual" else "time")
        assert get_checkpoint(db, "next_action")["branch_id"] == "B-001"
        assert not db.execute("SELECT * FROM blackboard_cards").fetchall()
        assert not db.execute("SELECT * FROM events WHERE event_type='SANDBOX_RUN'").fetchall()
        assert [x[0] for x in db.execute("SELECT status FROM branches")] == ["PENDING"] * 3
    moved = unpack_capsule(pack_capsule(root, tmp_path / "one.zip"), tmp_path / "new")
    update(moved, max_wall_hours=None)
    retry = MockBackend([VERDICT])
    result = await Runner(moved, retry).resume()
    assert result["status"] == "PAUSED" and result["iteration"] == 1
    assert [r.role for _, r in retry.calls] == ["critic"]
    assert (moved / "branches/B-001/notes.md").read_text() == "original draft"
    with closing(connect(moved)) as db:
        assert get_checkpoint(db, "pause_reason") == "iterations"
        assert not get_checkpoint(db, "inflight")
        assert db.execute("SELECT tier FROM blackboard_cards").fetchone()[0] == "L2"


async def test_pause_during_critic_finishes_and_commits(root):
    async def respond(spec, req):
        if req.role == "critic":
            Runner(root).pause()
            return VERDICT
        return INIT if req.role == "director" else CLAIM

    result = await Runner(root, MockBackend(respond)).run()
    assert result["status"] == "PAUSED" and result["iteration"] == 1
    assert (root / "blackboard/L2/L2-001.md").is_file()


async def test_waiting_tool_and_child_are_not_dispatched(root):
    async def respond(spec, req):
        if req.role == "director":
            return INIT
        Runner(root).pause()
        return {"tool_call": {"name": "python_sandbox", "input": "print(12345)"}}

    result = await Runner(root, MockBackend(respond)).run()
    assert result["status"] == "PAUSED"
    assert not list((root / "branches/B-001/scripts").glob("*"))
    retry = MockBackend(
        [{**NEXT, "outcome": "SPAWN_CHILDREN", "child_branches": INIT["branches"][:1]}]
    )
    result = await Runner(root, retry).resume()
    assert result["iteration"] == 1
    assert (
        len(retry.calls) == 1
        and "12345" in json.loads(retry.calls[0][1].prompt)["tool_results"][0]["result"]
    )
    with closing(connect(root)) as db:
        assert (
            db.execute("SELECT status FROM branches WHERE id='B-001.1'").fetchone()[0] == "PENDING"
        )


@pytest.mark.parametrize("remaining,reason", [(10, "quota_reserve"), (None, "quota_unknown")])
async def test_quota_before_critic_and_explicit_resume(root, monkeypatch, remaining, reason):
    update(root, codex_reserve_percent=10)
    samples = iter([80, 60, remaining, 50])

    async def quota(cli):
        return next(samples)

    monkeypatch.setattr(progress, "remaining_quota", quota)
    mock = MockBackend([INIT, CLAIM, VERDICT])
    result = await Runner(root, mock).run()
    assert result["status"] == "PAUSED" and len(mock.calls) == 2
    with closing(connect(root)) as db:
        assert get_checkpoint(db, "pause_reason") == reason
        assert get_checkpoint(db, "next_action")["role"] == "critic"
        assert not db.execute("SELECT 1 FROM blackboard_cards").fetchone()
    result = await Runner(root, mock).resume()
    assert result["iteration"] == 1 and [req.role for _, req in mock.calls] == [
        "director",
        "explorer",
        "critic",
    ]


def test_quota_windows():
    assert (
        _remaining(
            {"rateLimits": {"primary": {"usedPercent": 90}, "secondary": {"usedPercent": 65}}}
        )
        == 10
    )
    assert (
        _remaining(
            {"rateLimits": {"primary": {"usedPercent": 5}, "secondary": {"usedPercent": 95}}}
        )
        == 5
    )
    assert _remaining({"rateLimits": {"primary": None}}) is None


def test_timeout_modes_survive_budget_roundtrip(root):
    register_project(root)
    project = load_manifest(root)
    path = "/api/projects/" + project.project_id
    assert project.execution.cli_timeout_mode == "unlimited"
    assert "cli_timeout_mode" not in (root / "manifest.yaml").read_text(encoding="utf8")
    with TestClient(create_app()) as api:
        params = api.get(path + "/tree").json()["run_state"]["limits"]
        params["max_iterations"] = None
        for mode, seconds in (("total", 900), ("idle", 1800), ("unlimited", 1800)):
            params.update(cli_timeout_mode=mode, branch_timeout_seconds=seconds)
            assert api.put(path + "/budget", json=params).status_code == 200
            assert api.get(path + "/tree").json()["run_state"]["limits"] == params
        params["cli_timeout_mode"] = "invalid"
        assert api.put(path + "/budget", json=params).status_code == 422
    assert load_manifest(root).model_policy == project.model_policy


async def test_extend_budget_in_place(root):
    register_project(root)
    mock = MockBackend([INIT, NEXT, NEXT])
    assert (await Runner(root, mock).run())["iteration"] == 1
    policy = load_manifest(root).model_policy
    path = "/api/projects/" + load_manifest(root).project_id
    with TestClient(create_app()) as api:
        current = api.get(path + "/tree").json()["run_state"]
        assert current["pause_reason"] == "iterations"
        params = {**current["limits"], "max_wall_hours": None}
        assert api.put(path + "/budget", json=params).status_code == 422
        params["max_iterations"] = 2
        assert api.put(path + "/budget", json={**params, "model_policy": {}}).status_code == 422
        assert api.put(path + "/budget", json=params).status_code == 200
    assert load_manifest(root).model_policy == policy
    assert (await Runner(root, mock).resume())["iteration"] == 2
    assert len(mock.calls) == 3
