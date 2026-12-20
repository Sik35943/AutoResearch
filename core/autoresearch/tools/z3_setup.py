"""Provision an optional, machine-local solver after explicit user confirmation."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock, Timeout

from .. import config

_VERSION = "4.15.4.0"
# Official PyPI wheels for macOS (arm64, x64), Linux (x64, arm64), Windows (x86, x64).
_HASHES = (
    "407e825cc9211f95ef46bdc8d151bf630e7ab2d62a21d24cd74c09cc5b73f3aa",
    "00bd10c5a6a5f6112d3a9a810d0799227e52f76caa860dafa5e00966bb47eb13",
    "7e103a6f203f505b8b8b8e5c931cc407c95b61556512d4921c1ddc0b3f41b08e",
    "62c7e9cbdd711932301f29919ad9158de9b2f58b4d281dd259bbcd0a2f408ba1",
    "be3bc916545c96ffbf89e00d07104ff14f78336e55db069177a1bfbcc01b269d",
    "00e35b02632ed085ea8199fb230f6015e6fc40554a6680c097bd5f060e827431",
)
_PYTHON = Path("Scripts/python.exe" if os.name == "nt" else "bin/python")
_CHECK = """
import z3
s = z3.Solver()
s.add(False)
raise SystemExit(0 if s.check() == z3.unsat else 1)
"""


def _target() -> Path:
    tools = config.config_path().parent.expanduser().resolve() / "tools"
    root = tools / "z3"
    if any(p.suffix.lower() == ".arproj" for p in root.parents) or any(
        p.is_symlink() or p.is_junction() for p in (tools, root, tools / ".z3-install.lock")
    ):
        raise RuntimeError("Z3 工具目录不可用。请检查本机配置目录。")
    return root


def _uv() -> str | None:
    path = shutil.which("uv")
    if path and (os.name != "nt" or path.lower().endswith(".exe")):
        return str(Path(path).absolute())
    return None


def managed_z3() -> list[str]:
    """Only advertise environments published after a successful solver self-test."""
    try:
        target = _target()
        if (
            (target / _PYTHON).is_file()
            and (target / "pyvenv.cfg").is_file()
            and (target / ".z3-version").read_text(encoding="ascii") == _VERSION
        ):
            return [str(target / _PYTHON), "-I"]
    except (RuntimeError, OSError, UnicodeError):
        pass
    return []


def z3_installable() -> bool:
    try:
        return bool(_uv()) and not _target().exists()
    except (RuntimeError, OSError):
        return False


def _run(args: list[str], cwd: Path, timeout: int) -> None:
    # No custom indexes, command overrides, inherited venv or model credentials.
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "USERPROFILE", "HOME", "LOCALAPPDATA", "LANG"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update({key: str(cwd) for key in ("TMPDIR", "TEMP", "TMP")})
    subprocess.run(
        args,
        env=env,
        cwd=cwd,
        check=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _prepare(uv: str, folder: Path) -> Path:
    env = folder / "env"
    python = str(env / _PYTHON)
    interpreter = ">=3.12" if getattr(sys, "frozen", False) else sys.executable
    flags = ["--no-config", "--no-cache", "--no-python-downloads"]
    _run(
        [uv, "venv", *flags, "--no-project", "--relocatable", "--python", interpreter, str(env)],
        folder,
        30,
    )
    requirements = folder / "requirements.txt"
    hashes = " ".join("--hash=sha256:" + h for h in _HASHES)
    requirements.write_text(f"z3-solver=={_VERSION} {hashes}\n", encoding="ascii")
    _run(
        [
            uv,
            "pip",
            "install",
            *flags,
            "--python",
            python,
            "--default-index",
            "https://pypi.org/simple",
            "--no-deps",
            "--only-binary=:all:",
            "--require-hashes",
            "-r",
            str(requirements),
        ],
        folder,
        180,
    )
    _run([python, "-I", "-c", _CHECK], folder, 20)
    (env / ".z3-version").write_text(_VERSION, encoding="ascii")
    return env


def install_z3() -> None:
    """Publish one verified environment atomically. Never replace a pre-existing tree."""
    try:
        target = _target()
        target.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(target.parent / ".z3-install.lock", timeout=0):
            if managed_z3():
                return
            if target.exists():
                raise RuntimeError("Z3 工具目录已存在。请检查已有环境，未覆盖任何文件。")
            if not (uv := _uv()):
                raise RuntimeError("未找到 uv，请安装 uv 后重试。")
            with TemporaryDirectory(prefix=".z3-", dir=target.parent) as tmp:
                staged = _prepare(uv, Path(tmp))
                if _target() != target or target.exists():
                    raise RuntimeError("安装期间 Z3 目录发生变化，请重新检测。")
                staged.rename(target)
    except Timeout:
        raise RuntimeError("Z3 正在安装，请稍后重新检测。") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("Z3 安装超时，请检查网络连接后重试。") from None
    except subprocess.CalledProcessError:
        raise RuntimeError("Z3 安装或验证失败。请检查本机 Python、uv 和 PyPI 网络连接。") from None
    except OSError:
        raise RuntimeError("无法创建 Z3 独立环境，请检查本机工具目录权限和可用空间。") from None
