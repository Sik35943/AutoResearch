"""Exercise command dispatch with a real capsule and no network or model traffic."""

import json
import sys
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import pytest
import uvicorn

from autoresearch import cli, config
from autoresearch.engine.runner import Runner
from autoresearch.storage.capsule import load_manifest
from autoresearch.storage.db import connect, state


@pytest.fixture(autouse=True)
def machine_home(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "machine"))


def test_new_and_pack(tmp_path, capsys):
    workspace = tmp_path / "Research Vault"
    assert (
        cli.main(
            [
                "new",
                "trial",
                "--workspace",
                str(workspace),
                "--statement",
                "Prove a bound.",
                "--backend",
                "http_api",
                "--model",
                "exact-1",
                "--reasoning-effort",
                "medium",
                "--max-iterations",
                "10",
                "--no-exa",
            ]
        )
        == 0
    )
    root = Path(capsys.readouterr().out.strip())
    assert root == workspace / "trial.arproj"
    assert config.load_config().recent_projects[0].path == root
    project = load_manifest(root)
    assert project.problem.statement == "Prove a bound."
    assert project.model_policy.strict_pin and project.model_policy.halt_on_error
    assert project.model_policy.default.model_dump() == {
        "backend": "http_api",
        "model": "exact-1",
        "reasoning_effort": "medium",
    }
    assert project.execution.max_iterations == 10
    assert project.execution.enabled_tools.exa_search is False
    target = tmp_path / "trial.zip"
    assert cli.main(["pack", str(root), "--output", str(target)]) == 0
    with ZipFile(target) as archive:
        names = set(archive.namelist())
        assert {"trial.arproj/manifest.yaml", "trial.arproj/state.sqlite"} <= names
        assert not any(name.endswith(("machine.yaml", "-wal", "-shm")) for name in names)


def test_pause_is_a_persistent_request(capsule):
    with closing(connect(capsule)) as db:
        db.execute("UPDATE run_state SET status='RUNNING'")
        assert cli.main(["pause", str(capsule)]) == 0
        assert state(db)["status"] == "PAUSING"
        assert (
            db.execute("SELECT event_type FROM events ORDER BY seq DESC LIMIT 1").fetchone()[0]
            == "PAUSE_REQUESTED"
        )


@pytest.mark.parametrize("command", ["run", "resume"])
def test_resume_only_on_explicit_request(monkeypatch, capsule, command):
    calls = []

    async def run(self, *, resume=False):
        calls.append((self.root, resume))
        return {"status": "COMPLETED", "iteration": 3}

    monkeypatch.setattr(Runner, "run", run)
    assert cli.main([command, str(capsule)]) == 0
    assert calls == [(capsule, command == "resume")]


@pytest.mark.parametrize("options,port", [([], 8420), (["--port", "18420"], 18420)])
def test_serve_binds_loopback_and_respects_no_browser(monkeypatch, options, port):
    app = object()
    monkeypatch.setitem(
        sys.modules, "autoresearch.server.app", SimpleNamespace(create_app=lambda: app)
    )
    start = Mock()
    browser = Mock()
    monkeypatch.setattr(uvicorn, "run", start)
    monkeypatch.setattr("webbrowser.open", browser)
    assert cli.main(["serve", "--no-browser", *options]) == 0
    start.assert_called_once_with(app, host="127.0.0.1", port=port)
    browser.assert_not_called()


def test_doctor_prints_machine_summary(monkeypatch, capsys):
    report = {"cpu_count": 2, "backends": {}, "tools": {"lean4": False}}
    doctor = AsyncMock(return_value=report)
    monkeypatch.setattr(config, "doctor", doctor)
    if hasattr(cli, "doctor"):
        monkeypatch.setattr(cli, "doctor", doctor)
    assert cli.main(["doctor"]) == 0
    doctor.assert_awaited_once()
    assert json.loads(capsys.readouterr().out) == report


def test_serve_opens_browser_after_socket_ready(monkeypatch):
    app = object()
    monkeypatch.setitem(
        sys.modules, "autoresearch.server.app", SimpleNamespace(create_app=lambda: app)
    )
    opened = threading.Event()
    urls = []

    def browser(url):
        urls.append(url)
        opened.set()

    def start(*args, **kwargs):
        assert opened.wait(3)

    connect_stub = Mock(side_effect=[ConnectionRefusedError(), closing(Mock())])
    monkeypatch.setattr("socket.create_connection", connect_stub)
    monkeypatch.setattr(uvicorn, "run", start)
    monkeypatch.setattr("webbrowser.open", browser)
    assert cli.main(["serve"]) == 0
    assert connect_stub.call_count == 2
    assert urls == ["http://127.0.0.1:8420"]


def test_error_pause_is_signaled_to_shell(monkeypatch, capsule, capsys):
    report = {"status": "PAUSED_ON_ERROR", "last_error_code": "rate_limited"}
    run = AsyncMock(return_value=report)
    monkeypatch.setattr(Runner, "run", run)
    assert cli.main(["run", str(capsule)]) == 1
    run.assert_awaited_once()
    assert json.loads(capsys.readouterr().out) == report


def test_new_rejects_folder_escape(tmp_path):
    args = [
        "new",
        "../escape",
        "--workspace",
        str(tmp_path / "vault"),
        "--model",
        "pinned",
        "--statement",
        "Test",
    ]
    assert cli.main(args) == 1
    assert not (tmp_path / "escape.arproj").exists()
    assert not config.load_config().recent_projects


def test_sandbox_child_dispatches_before_parser(monkeypatch):
    worker = Mock()
    monkeypatch.setattr("autoresearch.tools._sandbox_worker.run", worker)
    monkeypatch.setattr(sys, "argv", ["autoresearch", "--sandbox-child", "3072"])
    assert cli.main() == 0
    worker.assert_called_once_with(3072)
