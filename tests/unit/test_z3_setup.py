"""Exercise the optional installer without invoking uv or touching the user's tools."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from filelock import FileLock

from autoresearch.tools import z3_setup

PYTHON = "Scripts/python.exe" if os.name == "nt" else "bin/python"


@pytest.fixture
def target(tmp_path, monkeypatch):
    home = tmp_path / "machine settings"
    monkeypatch.setenv("AUTORESEARCH_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda _: str(tmp_path / "uv.exe"))
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("unexpected command"))
    return home / "tools" / "z3"


def test_no_uv_is_a_clean_unavailable_state(target, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert not z3_setup.z3_installable()
    assert not z3_setup.managed_z3()
    with pytest.raises(RuntimeError):
        z3_setup.install_z3()
    assert not target.exists()


def test_existing_unmanaged_environment_is_preserved(target):
    target.mkdir(parents=True)
    private = target / "existing-file.txt"
    private.write_text("original", encoding="utf8")
    with pytest.raises(RuntimeError):
        z3_setup.install_z3()
    assert private.read_text(encoding="utf8") == "original"
    assert list(target.iterdir()) == [private]
    assert not z3_setup.managed_z3()


def test_parallel_install_cannot_touch_staging_area(target):
    target.parent.mkdir(parents=True)
    with (
        FileLock(target.parent / ".z3-install.lock", timeout=0),
        pytest.raises(RuntimeError, match="正在安装"),
    ):
        z3_setup.install_z3()
    assert not target.exists()


def test_refuses_install_inside_capsule(target, monkeypatch):
    capsule = target.parents[1] / "research.arproj"
    monkeypatch.setenv("AUTORESEARCH_HOME", str(capsule / "config"))
    assert not z3_setup.z3_installable()
    with pytest.raises(RuntimeError):
        z3_setup.install_z3()
    assert not capsule.exists()


def test_installer_accepts_no_package_or_command_parameters(target):
    with pytest.raises(TypeError):
        z3_setup.install_z3("other-package")
    with pytest.raises(TypeError):
        z3_setup.install_z3(index="https://untrusted.invalid/")
    assert not target.exists()


@pytest.mark.parametrize("failure", [None, "pip", "timeout", "verify"])
def test_staged_pinned_install_and_rollback(target, monkeypatch, failure):
    for key in ("UV_INDEX", "PIP_INDEX_URL", "UV_INSECURE_HOST", "OPENAI_API_KEY", "PYTHONPATH"):
        monkeypatch.setenv(key, "private-injected-value")
    staged = []
    commands = []

    def run(argv, **options):
        assert not isinstance(argv, str) and not options.get("shell")
        assert options["check"] and options["timeout"] > 0
        assert "private-injected-value" not in options["env"].values()
        args = list(map(str, argv))
        commands.append(args)
        if "venv" in args:
            assert "--no-config" in args and "--no-python-downloads" in args
            env_dir = Path(args[-1])
            assert env_dir.is_relative_to(target.parent) and env_dir != target
            staged.append(env_dir)
            (env_dir / PYTHON).parent.mkdir(parents=True)
            (env_dir / PYTHON).touch()
            (env_dir / "pyvenv.cfg").touch()
        elif "pip" in args:
            assert "--no-config" in args and "--no-deps" in args
            assert "--only-binary=:all:" in args and "--require-hashes" in args
            assert args[args.index("--default-index") + 1] == "https://pypi.org/simple"
            assert args[args.index("--python") + 1] == str(staged[0] / PYTHON)
            requirements = Path(args[args.index("-r") + 1]).read_text(encoding="utf8")
            assert re.search(r"z3-solver==[0-9.]+", requirements)
            assert re.search(r"--hash=sha256:[a-f0-9]{64}", requirements)
            assert "private-injected-value" not in requirements
            if failure == "pip":
                raise subprocess.CalledProcessError(1, args, stderr=b"private-injected-value")
            if failure == "timeout":
                raise subprocess.TimeoutExpired(args, options["timeout"])
        else:
            assert args[:3] == [str(staged[0] / PYTHON), "-I", "-c"]
            assert "import z3" in args[3]
            if failure == "verify":
                raise subprocess.CalledProcessError(2, args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert z3_setup.z3_installable()
    if failure:
        with pytest.raises(RuntimeError) as error:
            z3_setup.install_z3()
        assert "private-injected-value" not in str(error.value)
        assert not target.exists()
        assert not z3_setup.managed_z3()
        assert len(commands) == (3 if failure == "verify" else 2)
    else:
        z3_setup.install_z3()
        assert z3_setup.managed_z3() == [str(target / PYTHON), "-I"]
        assert not z3_setup.z3_installable()
        z3_setup.install_z3()
        assert len(commands) == 3
    assert len(staged) == 1 and not staged[0].exists()
