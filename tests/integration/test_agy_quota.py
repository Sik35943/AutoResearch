from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from autoresearch.backends import agy_quota
from autoresearch.backends.agy_cli import AgyCLI
from autoresearch.backends.mock import MockBackend
from autoresearch.engine.guardrails import Budget, get_checkpoint
from autoresearch.engine.runner import Runner
from autoresearch.server import routes_system
from autoresearch.server.app import create_app
from autoresearch.storage.capsule import create_capsule
from autoresearch.storage.db import connect


def sample(fraction=0.09):
    groups = [
        {
            "buckets": [
                {"id": "gemini-5h", "remaining_fraction": 0.71},
                {"id": "gemini-weekly", "remaining_fraction": fraction},
            ]
        },
        {
            "buckets": [
                {"id": "3p-weekly", "remaining_fraction": 0.62},
                {"id": "3p-5h", "remaining_fraction": 0.84},
            ]
        },
    ]
    return {"status": "SUCCESS", "command": {"data": {"groups": groups}}}


async def test_correct_pools(monkeypatch):
    async def read(cli):
        return agy_quota.quota_groups(sample())

    monkeypatch.setattr(agy_quota, "read_groups", read)
    assert await agy_quota.agy_remaining(AgyCLI(), "gemini-4-neon") == 9
    assert await agy_quota.agy_remaining(AgyCLI(), "claude-opus-5-5") == 62
    assert await agy_quota.agy_remaining(AgyCLI(), "unmapped") is None
    assert agy_quota.quota_groups(sample(0))["gemini"] == 0
    assert "gemini" not in agy_quota.quota_groups(sample(None))
    assert agy_quota.quota_groups({"status": "ERROR"}) == {}


@pytest.mark.parametrize("fraction,reason", [(0.1, "quota_reserve"), (None, "quota_unknown")])
async def test_director_pause_and_resume(monkeypatch, manifest, tmp_path, fraction, reason):
    async def read(cli):
        return agy_quota.quota_groups(sample(next(windows)))

    windows = iter([fraction, 0.7])
    monkeypatch.setattr(agy_quota, "read_groups", read)
    policy = manifest.model_policy.model_dump()
    policy["role_overrides"]["director"] = {
        "backend": "agy_cli",
        "model": "gemini-4-neon",
        "reasoning_effort": "xhigh",
    }
    manifest.model_policy = policy
    manifest.execution.enabled_tools.exa_search = False
    manifest.execution.agy_reserve_percent = 10
    root = create_capsule(tmp_path / "trial.arproj", manifest)
    with closing(connect(root)) as db:
        budget = Budget(SimpleNamespace(db=db, manifest=manifest))
        budget.elapsed = 72 * 3600
        assert budget.limit(10000) is None

    async def reply(spec, req):
        assert req.role == "director"
        Runner(root).pause()
        return {
            "initial_axioms": [],
            "known_barriers": [],
            "hidden_assumptions": [],
            "branches": [
                {"niche_tag": n, "title": n, "hypothesis": n, "epistemic_move": "TOY_PROBE"}
                for n in "AB"
            ],
        }

    mock = MockBackend(reply)
    assert (await Runner(root, mock).run())["status"] == "PAUSED"
    assert not mock.calls
    with closing(connect(root)) as db:
        assert get_checkpoint(db, "quota_backend") == "agy_cli"
        assert get_checkpoint(db, "pause_reason") == reason
    assert (await Runner(root, mock).resume())["status"] == "PAUSED"
    assert len(mock.calls) == 1 and mock.calls[0][0].backend == "agy_cli"


async def test_paper_guard_does_not_advance_research(tmp_path, manifest, monkeypatch):
    windows = iter([0.01, 0.65])

    async def read(cli):
        return agy_quota.quota_groups(sample(next(windows)))

    monkeypatch.setattr(agy_quota, "read_groups", read)
    manifest.model_policy = {"default": {"backend": "agy_cli", "model": "gemini-4-neon"}}
    manifest.execution.agy_reserve_percent = 10
    manifest.execution.enabled_tools.latex_compile = False
    root = create_capsule(tmp_path / "paper.arproj", manifest)
    mock = MockBackend([{"main_tex": r"\documentclass{article}\begin{document}Test\end{document}"}])
    assert (await Runner(root, mock).manuscript())["status"] == "PAUSED"
    assert not mock.calls
    assert (await Runner(root, mock).resume())["status"] == "IDLE"
    assert [call.role for _, call in mock.calls] == ["manuscript"]


def test_subscription_badge_reads_only_selected_backend(monkeypatch):
    calls = []

    async def codex(cli):
        calls.append("codex")
        return {"remaining": 67, "windows": []}

    async def agy(cli):
        calls.append("agy")
        return agy_quota.quota_groups(sample())

    monkeypatch.setattr(routes_system, "codex_quota_details", codex)
    monkeypatch.setattr(routes_system, "read_groups", agy)
    with TestClient(create_app()) as client:
        url = "/api/system/subscription?backend="
        result = client.get(url + "codex_cli")
        assert result.headers["cache-control"] == "no-store"
        assert result.json() == {"subscription": True, "remaining": 67, "windows": []}
        assert calls == ["codex"]
        assert client.get(url + "agy_cli").json()["groups"] == {"gemini": 9, "3p": 62}
        assert client.get(url + "http_api").status_code == 422
        config = client.get("/api/system/config").json()
        config["backends"]["codex_cli"]["auth_mode"] = "api_key"
        assert client.put("/api/system/config", json=config).status_code == 200
        assert client.get(url + "codex_cli").json() == {"subscription": False}
        assert calls == ["codex", "agy"]


def test_preview(monkeypatch):
    async def agy(cli):
        return agy_quota.quota_groups(sample())

    async def codex(cli):
        return 56

    monkeypatch.setattr(routes_system, "read_groups", agy)
    monkeypatch.setattr(routes_system, "remaining_quota", codex)
    with TestClient(create_app()) as client:
        response = client.get("/api/system/quota")
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "Codex": 56,
            "Antigravity · Gemini": 9,
            "Antigravity · Claude / GPT": 62,
        }
