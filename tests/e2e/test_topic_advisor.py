import json

import pytest
from fastapi.testclient import TestClient

from autoresearch.backends.base import BackendError, BackendErrorKind
from autoresearch.backends.mock import MockBackend
from autoresearch.config import MachineConfig, save_config
from autoresearch.engine import topic_advisor
from autoresearch.server.app import create_app

CHAT = "/api/topic-advisor/chat"
PIN = {"backend": "codex_cli", "model": "test-default", "reasoning_effort": "medium"}
DIRECTOR = {"backend": "agy_cli", "model": "test-director", "reasoning_effort": "xhigh"}
POLICY = {"default": PIN, "role_overrides": {"director": DIRECTOR}}
BODY = {
    "message": "I want to study measurement limits.",
    "model_policy": POLICY,
    "reserve_percent": 0,
}
FIRST = {
    "reply": "Which measurements are available?",
    "draft": {
        "title": "Measurement limits",
        "statement": "Study a bound.",
        "success_criteria": ["Provide a reproducible check."],
    },
}
SECOND = {
    "reply": "I incorporated your edits.",
    "draft": {**FIRST["draft"], "statement": "Study a bound with finite data."},
}


def test_chat_edits_no_creation_until_explicit_submit(tmp_path):
    workspace = tmp_path / "vault"
    save_config(MachineConfig(default_workspace_dir=workspace))
    mock = MockBackend([FIRST, SECOND])
    with TestClient(create_app(backend=mock)) as client:
        first = client.post(CHAT, json=BODY)
        assert first.status_code == 200 and first.json() == FIRST
        assert first.headers["cache-control"] == "no-store"
        assert not workspace.exists()
        draft = {**FIRST["draft"], "statement": "User edit."}
        history = [
            {"role": "user", "text": BODY["message"]},
            {"role": "assistant", "text": FIRST["reply"]},
        ]
        reply = client.post(
            CHAT, json={**BODY, "message": "Finite data only.", "history": history, "draft": draft}
        )
        assert reply.json() == SECOND
        assert not workspace.exists() and client.get("/api/projects").json() == []
        assert len(mock.calls) == 2
        for spec, req in mock.calls:
            assert spec.model_dump() == DIRECTOR and req.role == "director"
            assert req.sandbox_mode == "read-only" and not req.workdir.exists()
            assert "AutoResearch" in req.system_prompt
        data = json.loads(mock.calls[1][1].prompt)
        assert data["history"] == history and data["draft"] == draft
        assert set(data) == {"message", "history", "draft"}
        created = client.post(
            "/api/projects",
            json={
                "name": SECOND["draft"]["title"],
                "problem": SECOND["draft"],
                "model_policy": POLICY,
            },
        )
        assert created.status_code == 201
        assert created.json()["run_state"]["status"] == "IDLE"
        assert created.json()["problem"]["statement"] == SECOND["draft"]["statement"]
        assert len(mock.calls) == 2 and len(client.get("/api/projects").json()) == 1


@pytest.mark.parametrize(
    "reply",
    [
        {**FIRST, "create": True},
        {**FIRST, "draft": {**FIRST["draft"], "success_criteria": []}},
        {**FIRST, "draft": {**FIRST["draft"], "title": " "}},
        BackendError(
            BackendErrorKind.RATE_LIMITED, "private diagnostics", "codex_cli", "test-default"
        ),
    ],
)
def test_invalid_drafts_and_provider_failure_are_not_applied(reply):
    mock = MockBackend([reply])
    with TestClient(create_app(backend=mock)) as client:
        result = client.post(CHAT, json={**BODY, "model_policy": {"default": PIN}})
        assert result.status_code == 502 and "private diagnostics" not in result.text
        assert len(mock.calls) == 1 and mock.calls[0][0].model_dump() == PIN
        assert client.get("/api/projects").json() == []


def test_invalid_history_and_low_quota_never_dispatch(monkeypatch):
    async def quota(config, pin):
        assert pin.model_dump() == DIRECTOR
        return 8

    monkeypatch.setattr(topic_advisor, "subscription_remaining", quota)
    mock = MockBackend([])
    with TestClient(create_app(backend=mock)) as client:
        assert client.post(CHAT, json={**BODY, "reserve_percent": 10}).status_code == 429
        for invalid in [
            {"message": ""},
            {"create": True},
            {"history": [{"role": "system", "text": "test"}]},
        ]:
            assert client.post(CHAT, json={**BODY, **invalid}).status_code == 422
        assert not mock.calls
