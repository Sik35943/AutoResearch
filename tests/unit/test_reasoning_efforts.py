"""Offline regression coverage for model-specific Codex reasoning levels."""

import sys
from contextlib import closing
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from autoresearch import cli
from autoresearch.backends import cli_utils, codex_models
from autoresearch.backends.base import AgentInvocation, BackendError, BackendErrorKind
from autoresearch.backends.codex_cli import CodexCLI
from autoresearch.engine.guardrails import get_checkpoint, verify_policy
from autoresearch.models.manifest import Manifest, ModelPinSpec
from autoresearch.storage.capsule import create_capsule, load_manifest
from autoresearch.storage.db import connect, transaction

NEW_LEVELS = ("max", "ultra", "persistent")


def pin(effort):
    return {"backend": "codex_cli", "model": "exact-model", "reasoning_effort": effort}


def test_catalog_only_exposes_efforts_for_each_model():
    expected = {
        "full": ["low", "medium", "high", "xhigh", *NEW_LEVELS],
        "short": ["low", "medium", "high", "xhigh", "max"],
        "regular": ["medium", "high"],
    }
    for model, levels in expected.items():
        entry = codex_models._model(
            {
                "model": model,
                "supportedReasoningEfforts": [
                    {"reasoningEffort": level} for level in [*levels, "medium", "unknown"]
                ],
            }
        )
        assert entry is not None and entry.model == model
        assert entry.efforts == levels


@pytest.mark.parametrize("effort", NEW_LEVELS)
def test_new_persists_effort_and_codex_receives_exact_argument(tmp_path, monkeypatch, effort):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "machine"))
    monkeypatch.setattr(cli_utils, "resolve_command", lambda binary: ["fake-codex"])
    args = [
        "new",
        "trial",
        "--workspace",
        str(tmp_path),
        "--statement",
        "Check the finite domain.",
        "--criterion",
        "Verify all 8 inputs by enumeration.",
        "--model",
        "exact-model",
        "--reasoning-effort",
        effort,
        "--no-exa",
    ]
    assert cli.main(args) == 0
    policy = load_manifest(tmp_path / "trial.arproj").model_policy
    assert policy.strict_pin and policy.halt_on_error
    assert policy.default.model_dump() == pin(effort)
    req = AgentInvocation(role="explorer", workdir=tmp_path, prompt="test", system_prompt="agent")
    argv = CodexCLI().build_command(policy.for_role("explorer"), req, tmp_path / "result")
    assert argv[0:6] == [
        "fake-codex",
        "exec",
        "-m",
        "exact-model",
        "-c",
        f"model_reasoning_effort={effort}",
    ]
    assert argv.count("-c") == 1


def test_effort_only_change_cannot_bypass_a_role_checkpoint(tmp_path):
    data = Manifest(
        name="roles",
        problem={
            "title": "Finite set",
            "statement": "Check a bound.",
            "success_criteria": ["Verify all 8 cases."],
        },
        model_policy={"default": pin("max"), "role_overrides": {"critic": pin("persistent")}},
    )
    root = create_capsule(tmp_path / "roles.arproj", data)
    saved = load_manifest(root)
    assert saved.model_policy.for_role("explorer").reasoning_effort == "max"
    assert saved.model_policy.for_role("critic").reasoning_effort == "persistent"
    with closing(connect(root)) as db:
        with transaction(db):
            verify_policy(SimpleNamespace(db=db, manifest=saved))
        edited = saved.model_dump()
        edited["model_policy"]["role_overrides"]["critic"] = pin("ultra")
        changed = Manifest.model_validate(edited)
        with pytest.raises(BackendError) as err, transaction(db):
            verify_policy(SimpleNamespace(db=db, manifest=changed))
        assert err.value.kind == BackendErrorKind.MODEL_UNAVAILABLE
        assert get_checkpoint(db, "policy") == saved.model_policy.model_dump(mode="json")


@pytest.mark.parametrize("in_role", [True, False])
@pytest.mark.parametrize("criteria", [[], ["  "]])
def test_persistent_needs_a_stop_condition(in_role, criteria):
    policy = {"default": pin("medium" if in_role else "persistent")}
    if in_role:
        policy["role_overrides"] = {"critic": pin("persistent")}
    with pytest.raises(ValidationError):
        Manifest(
            name="empty",
            problem={"title": "Test", "statement": "Test", "success_criteria": criteria},
            model_policy=policy,
        )


@pytest.mark.parametrize("backend", ["agy_cli", "http_api"])
@pytest.mark.parametrize("effort", NEW_LEVELS)
def test_codex_levels_are_not_assumed_for_other_backends(backend, effort):
    with pytest.raises(ValidationError):
        ModelPinSpec(backend=backend, model="exact-model", reasoning_effort=effort)


def test_legacy_tuple_round_trip_and_unknown_level_rejection():
    for effort in (None, "low", "medium", "high", "xhigh"):
        assert ModelPinSpec.model_validate(pin(effort)).model_dump() == pin(effort)
    with pytest.raises(ValidationError):
        ModelPinSpec.model_validate(pin("unknown"))


async def test_reported_effort_downgrade_is_terminal(monkeypatch, tmp_path):
    script = tmp_path / "fake_codex.py"
    script.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "sys.stdin.buffer.read()\n"
        "with Path('calls').open('a') as stream: stream.write('1')\n"
        'print(\'{"type":"turn.completed","response":{"reasoning_effort":"xhigh"}}\')\n',
        encoding="utf8",
    )
    monkeypatch.setattr(cli_utils, "resolve_command", lambda binary: [sys.executable, str(script)])
    req = AgentInvocation(role="critic", workdir=tmp_path, system_prompt="agent", prompt="test")
    with pytest.raises(BackendError) as err:
        await CodexCLI().invoke(ModelPinSpec.model_validate(pin("ultra")), req)
    assert err.value.kind == BackendErrorKind.MODEL_UNAVAILABLE
    assert (tmp_path / "calls").read_text() == "1"
