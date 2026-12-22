"""Run only a local Python stand-in. No installed CLI or credentials are required."""

import json
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autoresearch.backends import cli_utils
from autoresearch.backends.agy_cli import AgyCLI
from autoresearch.backends.agy_models import list_agy_models, parse_agy_models
from autoresearch.backends.base import AgentInvocation, BackendError, BackendErrorKind
from autoresearch.backends.codex_cli import CodexCLI
from autoresearch.models.manifest import ModelPinSpec
from autoresearch.server import routes_system


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    path = tmp_path / "mock cli.py"
    # Fail safely if a code path accidentally bypasses the mocked resolver.
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(cli_utils, "resolve_command", lambda binary: [sys.executable, str(path)])
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setenv("CODEX_API_KEY", "dummy")

    def write(source):
        path.write_text(
            """import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
if '--help' not in args and '--version' not in args:
    prompt = sys.stdin.buffer.read().decode('utf8')
    with Path(__file__).with_suffix('.jsonl').open('a', encoding='utf8') as fp:
        fp.write(json.dumps(dict(args=args, prompt=prompt)) + '\\n')
"""
            + source,
            encoding="utf8",
        )
        return path.with_suffix(".jsonl")

    return write


@pytest.fixture
def request_data(tmp_path):
    return AgentInvocation(
        role="critic",
        system_prompt="independent review",
        prompt='数学 "input" & $HOME | <file>\n--model unexpected',
        workdir=tmp_path,
        output_schema={
            "type": "object",
            "required": ["ok"],
            "properties": {"ok": {"type": "boolean"}},
        },
        timeout_seconds=10,
    )


async def test_codex_arguments_and_stdin(fake_cli, manifest, request_data):
    calls = fake_cli(
        """
assert 'OPENAI_API_KEY' not in os.environ and 'CODEX_API_KEY' not in os.environ
schema = Path(args[args.index('--output-schema') + 1])
assert json.loads(schema.read_text(encoding='utf8'))['required'] == ['ok']
print(json.dumps({'type': 'thread.started', 'thread_id': 'fake'}))
Path(args[args.index('-o') + 1]).write_text('{"ok":true}', encoding="utf8")
"""
    )
    spec = manifest.model_policy.default
    backend = CodexCLI()
    req = request_data
    req.attached_images = [req.workdir / "first plot.png", req.workdir / "plot-2.png"]
    last = req.workdir / "output.txt"
    schema = req.workdir / "schema.json"
    expected = [
        "exec",
        "-m",
        spec.model,
        "-c",
        "model_reasoning_effort=medium",
        "-s",
        "read-only",
        "-C",
        str(req.workdir),
        "--ephemeral",
        "--skip-git-repo-check",
        "--json",
        "--output-schema",
        str(schema),
        "-i",
        str(req.attached_images[0]),
        "-i",
        str(req.attached_images[1]),
        "-o",
        str(last),
        "-",
    ]
    assert backend.build_command(spec, req, last, schema)[2:] == expected
    assert not {"OPENAI_API_KEY", "CODEX_API_KEY"} & backend.environment().keys()
    assert CodexCLI(auth_mode="api_key").environment()["OPENAI_API_KEY"] == "dummy"
    events = []

    async def collect(event):
        events.append(event)

    result = await backend.invoke(spec, req, on_stream=collect)
    assert result.model == spec.model and result.structured_json == {"ok": True}
    assert any(event.get("type") == "thread.started" for event in events)
    message = json.loads(calls.read_text(encoding="utf8"))
    assert req.prompt in message["prompt"] and req.system_prompt in message["prompt"]
    assert message["args"][-1] == "-" and "unexpected" not in " ".join(message["args"])


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (
            "print('HTTP 429 Too Many Requests', file=sys.stderr, flush=True)",
            BackendErrorKind.RATE_LIMITED,
        ),
        (
            "print(json.dumps({'type':'error', 'message':'429 rate limit exceeded'}), flush=True)",
            BackendErrorKind.RATE_LIMITED,
        ),
        (
            "print('HTTP 401 Unauthorized', file=sys.stderr, flush=True)",
            BackendErrorKind.AUTH_FAILED,
        ),
        (
            "print('insufficient_quota: quota exhausted', file=sys.stderr, flush=True)",
            BackendErrorKind.QUOTA_EXHAUSTED,
        ),
    ],
)
async def test_provider_error_interrupts_live_process(
    fake_cli, manifest, request_data, error, kind
):
    calls = fake_cli(error + "\ntime.sleep(20)\n")
    pin = manifest.model_policy.default
    started = time.monotonic()
    with pytest.raises(BackendError) as exc:
        await CodexCLI().invoke(pin, request_data)
    assert time.monotonic() - started < 7
    assert exc.value.kind == kind and exc.value.model == pin.model
    assert len(calls.read_text(encoding="utf8").splitlines()) == 1


async def test_codex_timeout(fake_cli, manifest, request_data):
    fake_cli("time.sleep(20)")
    request_data.timeout_seconds = 1
    with pytest.raises(BackendError) as exc:
        await CodexCLI().invoke(manifest.model_policy.default, request_data)
    assert exc.value.kind == BackendErrorKind.TIMEOUT


@pytest.mark.parametrize("mode", ["unlimited", "idle"])
async def test_cli_can_outlive_original_deadline(fake_cli, manifest, request_data, mode):
    fake_cli("""
for i in range(4):
    time.sleep(.35)
    if 'idle' in prompt:
        print(json.dumps({'type':'item.completed','item':{'type':'tool_call','tool':'search'}}),flush=True)
Path(args[args.index('-o') + 1]).write_text('{"ok":true}', encoding='utf8')
""")
    request_data.prompt = mode
    request_data.timeout_seconds = 1
    request_data.cli_timeout_mode = mode
    result = await CodexCLI().invoke(manifest.model_policy.default, request_data)
    assert result.structured_json == {"ok": True}


async def test_idle_timeout_ignores_noise(fake_cli, manifest, request_data):
    fake_cli("""
for i in range(16):
    print('{"type":"heartbeat"}',flush=True)
    time.sleep(.15)
""")
    request_data.timeout_seconds = 1
    request_data.cli_timeout_mode = "idle"
    with pytest.raises(BackendError, match="idle timeout") as exc:
        await CodexCLI().invoke(manifest.model_policy.default, request_data)
    assert exc.value.kind == BackendErrorKind.TIMEOUT


@pytest.mark.parametrize("invalid", ["not valid JSON", "{}", '{"ok":"string"}'])
async def test_codex_invalid_structured_output(fake_cli, manifest, request_data, invalid):
    fake_cli(f"Path(args[args.index('-o') + 1]).write_text({invalid!r})")
    with pytest.raises(BackendError) as exc:
        await CodexCLI().invoke(manifest.model_policy.default, request_data)
    assert exc.value.kind == BackendErrorKind.SCHEMA_VIOLATION


@pytest.mark.parametrize(("flags", "effort"), [("", None), ("--model MODEL", "medium")])
async def test_agy_unsupported_pin_does_not_launch(fake_cli, request_data, flags, effort):
    calls = fake_cli(f"if '--help' in args: print('agy -p --output-format --sandbox {flags}')")
    pin = ModelPinSpec(backend="agy_cli", model="pinned-1", reasoning_effort=effort)
    with pytest.raises(BackendError) as exc:
        await AgyCLI().invoke(pin, request_data)
    assert exc.value.kind == BackendErrorKind.MODEL_UNAVAILABLE
    assert not calls.exists()


async def test_agy_uses_detected_model_flag(fake_cli, request_data):
    calls = fake_cli(
        """
if '--help' in args:
    print('agy -p --output-format --sandbox --model MODEL')
else:
    print(json.dumps({'model':'pinned-1', 'response':json.dumps({'ok':True})}))
"""
    )
    pin = ModelPinSpec(backend="agy_cli", model="pinned-1")
    backend = AgyCLI()
    assert (await backend.check_health())["available"]
    result = await backend.invoke(pin, request_data)
    assert result.structured_json == {"ok": True}
    message = json.loads(calls.read_text(encoding="utf8"))
    assert message["args"] == [
        "-p",
        "-",
        "--output-format",
        "json",
        "--sandbox",
        "--model",
        pin.model,
    ]
    assert request_data.prompt in message["prompt"]


async def test_agy_rejects_model_substitution(fake_cli, request_data):
    calls = fake_cli(
        """
if '--help' in args:
    print('agy -p --output-format --sandbox --model MODEL')
else:
    print(json.dumps({'model':'alternate', 'response':json.dumps({'ok':True})}))
"""
    )
    pin = ModelPinSpec(backend="agy_cli", model="pinned-1")
    with pytest.raises(BackendError) as exc:
        await AgyCLI().invoke(pin, request_data)
    assert exc.value.kind == BackendErrorKind.MODEL_UNAVAILABLE
    assert len(calls.read_text(encoding="utf8").splitlines()) == 1


async def test_missing_agy_reports_unavailable(tmp_path):
    health = await AgyCLI(binary=str(tmp_path / "missing-agy")).check_health()
    assert not health["available"]


async def test_agy_stream_json_effort_and_structured_output(fake_cli, request_data):
    calls = fake_cli(
        """
if '--help' in args:
    print('Usage: agy --input-format --output-format --sandbox --disable-slash-commands --model --effort --json-schema')
elif '--version' in args:
    print('1.6.1')
else:
    payload = json.loads(prompt)
    assert payload['event'] == 'user'
    assert 'independent review' in payload['message']['content']
    schema_path = Path(args[args.index('--json-schema') + 1])
    assert json.loads(schema_path.read_text(encoding='utf8'))['required'] == ['ok']
    print(json.dumps({'event': 'init', 'init': {'model': 'gemini-4-neon'}}), flush=True)
    print(json.dumps({'event': 'step_update', 'step_update': {'step_type': 'agent_response', 'state': 'DONE'}}), flush=True)
    print(json.dumps({
        'event': 'result',
        'result': {
            'status': 'SUCCESS',
            'response': 'extra prose before json',
            'structured_output': {'ok': True},
        },
    }), flush=True)
"""
    )
    pin = ModelPinSpec(backend="agy_cli", model="gemini-4-neon", reasoning_effort="xhigh")
    backend = AgyCLI()
    health = await backend.check_health()
    assert health["available"] and health["version"] == "1.6.1"
    assert health["effort_flag"] == "--effort" and health["supports_stream_input"]
    streamed = []

    async def on_stream(ev):
        streamed.append(ev)

    result = await backend.invoke(pin, request_data, on_stream=on_stream)
    assert result.model == "gemini-4-neon"
    assert result.structured_json == {"ok": True}
    assert any(ev.get("event") == "init" for ev in streamed)
    message = json.loads(calls.read_text(encoding="utf8"))
    assert message["args"][:7] == [
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--sandbox",
        "--disable-slash-commands",
        "--model",
    ]
    assert "--effort" in message["args"]
    assert message["args"][message["args"].index("--effort") + 1] == "xhigh"
    assert "--json-schema" in message["args"]


async def test_agy_stream_json_rejects_init_model_mismatch(fake_cli, request_data):
    fake_cli(
        """
if '--help' in args:
    print('agy --input-format --output-format --sandbox --model --effort')
elif '--version' in args:
    print('1.6.1')
else:
    print(json.dumps({'event': 'init', 'init': {'model': 'wrong-model'}}), flush=True)
"""
    )
    pin = ModelPinSpec(backend="agy_cli", model="gemini-4-neon", reasoning_effort="high")
    with pytest.raises(BackendError) as exc:
        await AgyCLI().invoke(pin, request_data)
    assert exc.value.kind == BackendErrorKind.MODEL_UNAVAILABLE


async def test_agy_stream_json_classifies_effort_conflict(fake_cli, request_data):
    fake_cli(
        """
if '--help' in args:
    print('agy --input-format --output-format --sandbox --model --effort')
elif '--version' in args:
    print('1.6.1')
else:
    print(json.dumps({
        'event': 'result',
        'result': {
            'status': 'ERROR',
            'error': 'invalid model selection: --effort is not supported for model "gemini-pro-orchestrator"',
        },
    }), flush=True)
    sys.exit(1)
"""
    )
    pin = ModelPinSpec(
        backend="agy_cli", model="gemini-pro-orchestrator", reasoning_effort="high"
    )
    with pytest.raises(BackendError) as exc:
        await AgyCLI().invoke(pin, request_data)
    assert exc.value.kind == BackendErrorKind.MODEL_UNAVAILABLE


def test_parse_agy_models_groups_variants_and_preserves_fixed():
    sample = (
        "gemini-4-neon-high\tGemini Neon (High)\n"
        "gemini-4-neon-xhigh\tGemini Neon (XHigh)\n"
        "gemini-4-neon-low\tGemini Neon (Low)\n"
        "gemini-4-neon-medium\tGemini Neon (Medium)\n"
        "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
        "claude-opus-5-5-low\tClaude Opus 5.5 (Low)\n"
        "gemini-pro-orchestrator-neon\tOrchestrator (Neon)\n"
        "gemini-pro-orchestrator\tOrchestrator (Carbon)\n"
    )
    models = parse_agy_models(sample)
    by_id = {m.model: m for m in models}
    assert list(by_id) == [
        "gemini-4-neon",
        "claude-opus-5-5",
        "gemini-pro-orchestrator-neon",
        "gemini-pro-orchestrator",
    ]
    assert by_id["gemini-4-neon"].display_name == "Gemini Neon"
    assert by_id["gemini-4-neon"].efforts == ["low", "medium", "high", "xhigh"]
    assert by_id["claude-opus-5-5"].efforts == ["low", "high"]
    assert by_id["gemini-pro-orchestrator-neon"].efforts == []
    assert by_id["gemini-pro-orchestrator"].efforts == []


async def test_agy_models_list_and_route(fake_cli, monkeypatch, tmp_path):
    fake_cli(
        """
if 'models' in args:
    print('gemini-4-neon-xhigh\\tGemini Neon (XHigh)')
    print('gemini-4-neon-high\\tGemini Neon (High)')
    print('gemini-pro-orchestrator\\tOrchestrator (Carbon)')
"""
    )
    models = await list_agy_models(AgyCLI())
    assert [m.model for m in models] == ["gemini-4-neon", "gemini-pro-orchestrator"]
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "machine"))
    app = FastAPI()
    app.include_router(routes_system.router)
    with TestClient(app) as client:
        res = client.get("/api/system/agy/models")
        assert res.status_code == 200
        payload = res.json()
        assert payload[0]["model"] == "gemini-4-neon"
        assert payload[0]["efforts"] == ["high", "xhigh"]
        assert payload[1]["efforts"] == []


def test_windows_shim_without_shell_interpolation(tmp_path, monkeypatch):
    shim = tmp_path / "codex test.ps1"
    monkeypatch.setattr(cli_utils, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(cli_utils.shutil, "which", lambda binary: str(shim))
    assert cli_utils.argv("codex", "exec", "-") == [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(shim),
        "exec",
        "-",
    ]
    shim = tmp_path / "codex.cmd"
    with pytest.raises(ValueError):
        cli_utils.argv("codex", "exec", "-C", "x&unexpected", "-")
