"""Opt-in Lean installation. Discovery performs no downloads and runs no installers."""

import hashlib
import io
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from filelock import FileLock, Timeout

from ..config import config_path

# Digests from https://github.com/leanprover/elan/releases/tag/v4.5.0.
_RELEASE = "https://github.com/leanprover/elan/releases/download/v4.5.0"
_SHA256 = {
    "elan-x86_64-pc-windows-msvc.zip": "299606d5465efeb44be5601366c4867e668ca0bad96cf3d4e25654f8e271853c",
    "elan-x86_64-apple-darwin.tar.gz": "bc2d0b6e303237480fe03080469f758748775a3f84d84c979e6ecce0517f425e",
    "elan-aarch64-apple-darwin.tar.gz": "168e74a381e01c4d6d322f04dc72ab08fec416cbfb3aaa7805f209231f61acf6",
    "elan-x86_64-unknown-linux-gnu.tar.gz": "797beeb1244d07a6887942f85b32b5c03339c5a69adbb24ffa6ca747eb6bd5e4",
    "elan-aarch64-unknown-linux-gnu.tar.gz": "bcbd317af7c5b6a14c55cbaa601045f4bd2513ec36ae38cc0764bd894e270695",
}
_EXE = ".exe" if sys.platform == "win32" else ""
_LEAN = "lean" + _EXE
_MARKER = ".autoresearch-lean.sha256"


def _asset() -> str:
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    suffix = {
        "win32": "pc-windows-msvc.zip",
        "darwin": "apple-darwin.tar.gz",
        "linux": "unknown-linux-gnu.tar.gz",
    }.get(sys.platform, "")
    return f"elan-{arch}-{suffix}"


def _root() -> Path:
    base = config_path().parent.resolve()
    root = base / "tools" / "lean4"
    if any(p.suffix.lower() == ".arproj" for p in (base, *base.parents)) or root.resolve() != root:
        raise RuntimeError("Lean 4 安装目录必须位于本机配置目录内，且在项目之外。")
    return root


def lean_installable() -> bool:
    try:
        return not (_root() / "stable").exists() and (
            _asset() in _SHA256 or bool(shutil.which("elan"))
        )
    except (OSError, RuntimeError):
        return False


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def managed_lean() -> list[str]:
    """Return only a verified path in the published toolchain, never a command from disk."""
    try:
        toolchain = _root() / "stable"
        binary = toolchain / "bin" / _LEAN
        marker = toolchain / _MARKER
        if (
            binary.resolve() == binary
            and marker.resolve() == marker
            and marker.is_file()
            and os.access(binary, os.X_OK)
            and marker.read_text(encoding="ascii").strip() == _digest(binary)
        ):
            return [str(binary)]
    except (OSError, RuntimeError, UnicodeError):
        pass
    return []


def _download_elan() -> bytes:
    asset = _asset()
    if asset not in _SHA256:
        raise RuntimeError("此平台请先手动安装 Lean 4 或 elan。")
    payload = bytearray()
    deadline = time.monotonic() + 90
    with httpx.stream(
        "GET", f"{_RELEASE}/{asset}", timeout=30, follow_redirects=True, trust_env=False
    ) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            if len(payload) + len(chunk) > 8 << 20 or time.monotonic() > deadline:
                raise RuntimeError("elan 下载超时或超出预期大小。")
            payload.extend(chunk)
    if hashlib.sha256(payload).hexdigest() != _SHA256[asset]:
        raise RuntimeError("elan 下载包 SHA-256 校验失败，已停止安装。")
    # Read one fixed member directly. Never unpack archive paths on the host.
    if asset.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            return archive.read("elan-init.exe")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        binary = archive.extractfile("elan-init")
        if binary is None:
            raise RuntimeError("elan 下载包缺少可执行文件。")
        return binary.read()


def _run(argv: list[str], home: Path, timeout: int) -> str:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL"}
    }
    env.update(
        {k: str(home) for k in ("HOME", "USERPROFILE", "TMP", "TEMP", "TMPDIR", "ELAN_HOME")}
    )
    env["ELAN_GITHUB_TOKEN_SOURCE"] = "none"
    return subprocess.run(
        argv,
        cwd=home,
        env=env,
        timeout=timeout,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def _stage(home: Path, target: Path) -> None:
    # Elan dispatches by basename. Run only its toolchain subcommand, never its
    # shell/profile installer, then keep just the resolved stable Lean toolchain.
    elan = home / ("elan" + _EXE)
    if source := shutil.which("elan"):
        shutil.copyfile(source, elan)
    else:
        elan.write_bytes(_download_elan())
    elan.chmod(0o700)
    _run([str(elan), "toolchain", "install", "leanprover/lean4:stable"], home, 1200)
    candidates = list((home / "toolchains").glob("*/bin/" + _LEAN))
    if len(candidates) != 1 or candidates[0].resolve() != candidates[0]:
        raise RuntimeError("未找到唯一的 Lean 4 编译器。")
    lean = candidates[0]
    if "Lean (version 4." not in _run([str(lean), "--version"], home, 30):
        raise RuntimeError("Lean 4 版本验证失败。")
    package = lean.parent.parent
    (package / _MARKER).write_text(_digest(lean), encoding="ascii")
    package.rename(target)


def install_lean() -> None:
    """Install only on explicit request. No tools are published on failure."""
    try:
        root = _root()
        root.mkdir(parents=True, exist_ok=True)
        target = root / "stable"
        with FileLock(root / ".install.lock", timeout=0):
            if managed_lean():
                return
            if target.exists() or target.is_symlink():
                raise RuntimeError("本地 Lean 4 目录异常，请检查已有安装。")
            with TemporaryDirectory(dir=root) as directory:
                _stage(Path(directory), target)
    except Timeout:
        raise RuntimeError("Lean 4 正在安装中，请稍后重新检测。") from None
    except (httpx.TimeoutException, subprocess.TimeoutExpired):
        raise RuntimeError("Lean 4 安装超时，请检查网络连接后再试。") from None
    except (
        OSError,
        httpx.HTTPError,
        subprocess.SubprocessError,
        tarfile.TarError,
        zipfile.BadZipFile,
        KeyError,
    ):
        raise RuntimeError("Lean 4 安装失败，请检查网络、目录权限和磁盘空间。") from None
