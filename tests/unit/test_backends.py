import json

import httpx
import pytest

from autoresearch.backends.base import AgentInvocation, AgentResult, BackendError, BackendErrorKind
from autoresearch.backends.codex_cli import CodexCLI
from autoresearch.backends.http_api import HTTPBackend
from autoresearch.backends.mock import MockBackend
from autoresearch.backends.registry import invoke_pinned
from autoresearch.config import MachineConfig, load_config, register_project, save_config
from autoresearch.models.manifest import ModelPolicy


@pytest.fixture
def request_model(tmp_path):
    return AgentInvocation(
        role="explorer",
        workdir=tmp_path / "spaces in path",
        sandbox_mode="workspace-write",
        prompt="untrusted & text",
        system_prompt="instructions",
        output_schema={"type": "object", "required": ["title"]},
        attached_images=[],
    )


async def test_no_override_or_automatic_second_dispatch(manifest, request_model):
    bad = manifest.model_policy.model_copy(update={"strict_pin": False})
    wrong = AgentResult(
        raw_text="irrelevant", backend="codex_cli", model="other", duration_seconds=1
    )
    mock = MockBackend([wrong, wrong])
    with pytest.raises(BackendError):
        await invoke_pinned(bad, request_model, MachineConfig(), mock)
    assert not mock.calls
    with pytest.raises(BackendError, match="Strict pin mismatch"):
        await invoke_pinned(manifest.model_policy, request_model, MachineConfig(), mock)
    assert len(mock.calls) == 1


async def test_429_stops_without_fallback(request_model, tmp_path):
    calls = []

    def respond(req):
        calls.append(json.loads(req.content))
        return httpx.Response(429, json={"error": {"message": "rate limit exceeded"}})

    policy = ModelPolicy(
        default={"backend": "http_api", "model": "exact", "reasoning_effort": "high"}
    )
    backend = HTTPBackend("http://127.0.0.1:1234", "", transport=httpx.MockTransport(respond))
    with pytest.raises(BackendError) as err:
        await invoke_pinned(policy, request_model, MachineConfig(), backend)
    assert err.value.kind == BackendErrorKind.RATE_LIMITED
    assert [(x["model"], x["reasoning_effort"]) for x in calls] == [("exact", "high")]


def test_argv_and_subscription(monkeypatch, manifest, request_model, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("CODEX_API_KEY", "secret")
    monkeypatch.setattr(
        "autoresearch.backends.cli_utils.resolve_command",
        lambda binary: [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            "C:/space path/codex.ps1",
        ],
    )
    req = request_model
    req.attached_images = [tmp_path / "one image.png"]
    cli = CodexCLI()
    argv = cli.build_command(
        manifest.model_policy.default, req, tmp_path / "out", tmp_path / "schema.json"
    )
    assert argv[6:] == [
        "exec",
        "-m",
        "pinned-1",
        "-c",
        "model_reasoning_effort=medium",
        "-s",
        "workspace-write",
        "-C",
        str(req.workdir),
        "--ephemeral",
        "--skip-git-repo-check",
        "--json",
        "--output-schema",
        str(tmp_path / "schema.json"),
        "-i",
        str(req.attached_images[0]),
        "-o",
        str(tmp_path / "out"),
        "-",
    ]
    assert req.prompt not in " ".join(argv)
    assert not {"OPENAI_API_KEY", "CODEX_API_KEY"} & cli.environment().keys()


async def test_schema_violation_does_not_retry(manifest, request_model):
    mock = MockBackend([{}, {"title": "second"}])
    with pytest.raises(BackendError) as err:
        await invoke_pinned(manifest.model_policy, request_model, MachineConfig(), mock)
    assert err.value.kind == BackendErrorKind.SCHEMA_VIOLATION
    assert len(mock.calls) == 1


def test_machine_preferences_outside_capsule(capsule, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "never-serialize")
    config = MachineConfig(default_workspace_dir=tmp_path)
    path = tmp_path / "settings" / "machine.yaml"
    save_config(config, path)
    register_project(capsule, path)
    register_project(capsule, path)
    assert [r.path for r in load_config(path).recent_projects] == [capsule]
    assert "never-serialize" not in path.read_text(encoding="utf8")
    assert not (capsule / "machine.yaml").exists()
