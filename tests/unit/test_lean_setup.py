"""Exercise only the opt-in install transaction. Never run or download an actual tool."""

import os
import subprocess
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from autoresearch.tools import lean_setup

LEAN = "lean.exe" if os.name == "nt" else "lean"
VERSION = "Lean (version 4.1.0, commit 123abc, Release)"


@pytest.fixture
def machine(tmp_path, monkeypatch):
    root = tmp_path / "machine"
    monkeypatch.setenv("AUTORESEARCH_HOME", str(root))
    monkeypatch.setenv("ELAN_HOME", str(tmp_path / "user-elan"))
    monkeypatch.setattr(lean_setup.shutil, "which", lambda _: None)
    return root


def test_detection_never_bootstraps(machine, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("capability detection attempted to install or execute a program")

    monkeypatch.setattr(lean_setup, "_run", unexpected)
    monkeypatch.setattr(lean_setup, "_download_elan", unexpected)
    assert isinstance(lean_setup.lean_installable(), bool)
    assert lean_setup.managed_lean() == []
    assert not machine.exists()


def fake_toolchain(home):
    binary = home / "toolchains" / "leanprover--lean4---v4.1.0" / "bin" / LEAN
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"lean fixture")
    binary.chmod(0o755)
    return binary


@pytest.mark.parametrize("existing", [False, True], ids=["bootstrap", "local-elan"])
def test_install_is_private_and_idempotent(machine, monkeypatch, existing):
    calls = []
    user_home = Path(os.environ["ELAN_HOME"])
    user_elan = machine.parent / ("elan.exe" if os.name == "nt" else "elan")
    if existing:
        user_elan.write_bytes(b"elan fixture")
        user_elan.chmod(0o755)
        monkeypatch.setattr(
            lean_setup.shutil, "which", lambda app: str(user_elan) if app == "elan" else None
        )

    def download():
        assert not existing
        return b"elan fixture"

    def run(argv, home, timeout):
        assert timeout > 0
        assert home.is_relative_to(machine / "tools")
        command = Path(argv[0])
        assert command.is_relative_to(machine / "tools")
        calls.append(command.stem)
        if command.stem == "elan":
            assert command.read_bytes() == b"elan fixture"
            assert argv[1:] == ["toolchain", "install", "leanprover/lean4:stable"]
            fake_toolchain(home)
            return ""
        assert command.name == LEAN and argv[1:] == ["--version"]
        return VERSION

    monkeypatch.setattr(lean_setup, "_download_elan", download)
    monkeypatch.setattr(lean_setup, "_run", run)
    lean_setup.install_lean()
    (binary,) = lean_setup.managed_lean()
    binary = Path(binary)
    assert binary.is_absolute() and binary.is_relative_to(machine / "tools" / "lean4")
    assert binary.read_bytes() == b"lean fixture"
    lean_setup.install_lean()
    assert calls == ["elan", "lean"]
    assert Path(os.environ["ELAN_HOME"]) == user_home and not user_home.exists()
    if existing:
        assert user_elan.read_bytes() == b"elan fixture"
    binary.write_bytes(b"tampered file")
    assert lean_setup.managed_lean() == []


@pytest.mark.parametrize("cause", ["process", "missing", "wrong-version", "timeout"])
def test_incomplete_install_is_not_registered(machine, monkeypatch, cause):
    def run(argv, home, timeout):
        if cause == "timeout":
            raise subprocess.TimeoutExpired("private-diagnostic-text", timeout)
        if cause == "process":
            raise OSError("private-diagnostic-text")
        if Path(argv[0]).stem == "elan" and cause != "missing":
            fake_toolchain(home)
        return "Lean (version 3.0.0, private-diagnostic-text)"

    monkeypatch.setattr(lean_setup, "_run", run)
    monkeypatch.setattr(lean_setup, "_download_elan", lambda: b"elan fixture")
    with pytest.raises(RuntimeError) as exc:
        lean_setup.install_lean()
    assert "private-diagnostic-text" not in str(exc.value)
    assert str(machine) not in str(exc.value)
    assert lean_setup.managed_lean() == []


def test_bad_download_never_executes(machine, monkeypatch):
    requested = []

    @contextmanager
    def stream(method, url, **kwargs):
        requested.append(url)
        yield httpx.Response(200, content=b"wrong archive", request=httpx.Request(method, url))

    def unexpected(*args, **kwargs):
        pytest.fail("unverified installer executed")

    monkeypatch.setattr(httpx, "stream", stream)
    monkeypatch.setattr(lean_setup, "_asset", lambda: "elan-x86_64-pc-windows-msvc.zip")
    monkeypatch.setattr(lean_setup, "_run", unexpected)
    with pytest.raises(RuntimeError, match="SHA-256"):
        lean_setup.install_lean()
    assert len(requested) == 1
    assert requested[0].startswith("https://github.com/leanprover/elan/releases/download/")
    assert lean_setup.managed_lean() == []


def test_install_refuses_capsule_destination(tmp_path, monkeypatch):
    target = tmp_path / "private.arproj" / "machine"
    monkeypatch.setenv("AUTORESEARCH_HOME", str(target))
    monkeypatch.setattr(lean_setup, "_download_elan", lambda: pytest.fail("unexpected download"))
    monkeypatch.setattr(lean_setup, "_run", lambda *args: pytest.fail("unexpected process"))
    assert not lean_setup.lean_installable() and not lean_setup.managed_lean()
    with pytest.raises(RuntimeError):
        lean_setup.install_lean()
    assert not target.exists()


def test_installer_process_has_a_private_home_and_no_credentials(machine, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "private")
    monkeypatch.setenv("OPENAI_API_KEY", "private")

    def run(argv, *, env, cwd, timeout, **kwargs):
        assert Path(cwd) == machine and 0 < timeout <= 30
        assert "GITHUB_TOKEN" not in env and "OPENAI_API_KEY" not in env
        assert Path(env["ELAN_HOME"]) == Path(env["HOME"]) == machine
        return subprocess.CompletedProcess(argv, 0, stdout=VERSION)

    monkeypatch.setattr(subprocess, "run", run)
    assert lean_setup._run(["lean", "--version"], machine, 30) == VERSION
