"""Opt-in LaTeX (Tectonic) installation. Discovery performs no downloads."""

import hashlib
import io
import os
import platform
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

_VERSION = "0.17.0"
_RELEASE = (
    f"https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%40{_VERSION}"
)
# Official GitHub Release asset digests for tectonic@0.17.0.
_SHA256 = {
    f"tectonic-{_VERSION}-x86_64-pc-windows-msvc.zip": (
        "f61ce51f0b0ade1015b7de7ef368541c5424e9756ecbd0d7af97d6d48030845f"
    ),
    f"tectonic-{_VERSION}-aarch64-apple-darwin.tar.gz": (
        "a3f1cac7c5678f01661a92212f58480ae3b0634115d880dbc59e2953ded45667"
    ),
    f"tectonic-{_VERSION}-x86_64-apple-darwin.tar.gz": (
        "7c90ef5b6ddb1eb1937e4337add5237b79338e4b9676459fa91187d24d6cdf80"
    ),
    f"tectonic-{_VERSION}-x86_64-unknown-linux-gnu.tar.gz": (
        "1a715688baf591e650c8aeb160ae934e181685eecbb38b317de30b269ac5d606"
    ),
    f"tectonic-{_VERSION}-aarch64-unknown-linux-musl.tar.gz": (
        "b10954a95404f3ab2328d2fa59a5ebab8e657f893fab096f98be8db7c0c979b8"
    ),
}
_EXE = ".exe" if sys.platform == "win32" else ""
_BIN = "tectonic" + _EXE
_MARKER = ".autoresearch-latex.sha256"
_MAX_BYTES = 100 << 20


def _asset() -> str:
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    if sys.platform == "win32" and arch == "x86_64":
        return f"tectonic-{_VERSION}-x86_64-pc-windows-msvc.zip"
    if sys.platform == "darwin" and arch in {"x86_64", "aarch64"}:
        return f"tectonic-{_VERSION}-{arch}-apple-darwin.tar.gz"
    if sys.platform == "linux":
        if arch == "x86_64":
            return f"tectonic-{_VERSION}-x86_64-unknown-linux-gnu.tar.gz"
        if arch == "aarch64":
            return f"tectonic-{_VERSION}-aarch64-unknown-linux-musl.tar.gz"
    return ""


def _root() -> Path:
    base = config_path().parent.expanduser().resolve()
    root = base / "tools" / "latex"
    if (
        any(p.suffix.lower() == ".arproj" for p in (base, *base.parents))
        or root.resolve() != root
        or any(
            p.is_symlink() or p.is_junction()
            for p in (base / "tools", root, root / ".install.lock")
        )
    ):
        raise RuntimeError("LaTeX 工具目录必须位于本机配置目录内，且在项目之外。")
    return root


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def managed_latex() -> str | None:
    """Return a verified managed Tectonic binary path, never trusting unverified files."""
    try:
        folder = _root() / f"tectonic-{_VERSION}"
        binary = folder / _BIN
        marker = folder / _MARKER
        if (
            binary.resolve() == binary
            and marker.resolve() == marker
            and binary.is_file()
            and marker.is_file()
            and os.access(binary, os.X_OK)
            and marker.read_text(encoding="ascii").strip() == _digest(binary)
        ):
            return str(binary)
    except (OSError, RuntimeError, UnicodeError):
        pass
    return None


def latex_installable() -> bool:
    try:
        return not (_root() / f"tectonic-{_VERSION}").exists() and _asset() in _SHA256
    except (OSError, RuntimeError):
        return False


def _download_tectonic() -> bytes:
    asset = _asset()
    if asset not in _SHA256:
        raise RuntimeError("当前平台请手动安装 Tectonic、XeLaTeX 或 pdfLaTeX。")
    payload = bytearray()
    deadline = time.monotonic() + 180
    with httpx.stream(
        "GET", f"{_RELEASE}/{asset}", timeout=30, follow_redirects=True, trust_env=False
    ) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            if len(payload) + len(chunk) > _MAX_BYTES or time.monotonic() > deadline:
                raise RuntimeError("Tectonic 下载超时或超出预期大小。")
            payload.extend(chunk)
    if hashlib.sha256(payload).hexdigest() != _SHA256[asset]:
        raise RuntimeError("Tectonic 下载包 SHA-256 校验失败，已停止安装。")
    if asset.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            return archive.read("tectonic.exe")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        member = next(
            (m for m in archive.getmembers() if m.isfile() and Path(m.name).name == "tectonic"),
            None,
        )
        if member is None:
            raise RuntimeError("Tectonic 下载包缺少可执行文件。")
        extracted = archive.extractfile(member)
        if extracted is None:
            raise RuntimeError("Tectonic 下载包无法读取可执行文件。")
        return extracted.read()


def _verify_binary(binary: Path, workdir: Path) -> None:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL"}
    }
    env.update({k: str(workdir) for k in ("HOME", "USERPROFILE", "TMP", "TEMP", "TMPDIR")})
    out = subprocess.run(
        [str(binary), "--version"],
        cwd=workdir,
        env=env,
        timeout=30,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout
    if "tectonic" not in out.lower():
        raise RuntimeError("Tectonic 版本验证失败。")


def install_latex() -> None:
    """Install Tectonic atomically into the machine-local AutoResearch tools directory."""
    try:
        root = _root()
        root.mkdir(parents=True, exist_ok=True)
        target = root / f"tectonic-{_VERSION}"
        with FileLock(root / ".install.lock", timeout=0):
            if managed_latex():
                return
            if target.exists() or target.is_symlink():
                raise RuntimeError("本地 LaTeX 工具目录已存在，未覆盖任何文件。")
            with TemporaryDirectory(prefix=".latex-", dir=root) as directory:
                stage = Path(directory) / "pkg"
                stage.mkdir()
                binary = stage / _BIN
                binary.write_bytes(_download_tectonic())
                binary.chmod(0o755)
                _verify_binary(binary, Path(directory))
                (stage / _MARKER).write_text(_digest(binary), encoding="ascii")
                stage.rename(target)
    except Timeout:
        raise RuntimeError("LaTeX 正在安装中，请稍后重新检测。") from None
    except (httpx.TimeoutException, subprocess.TimeoutExpired):
        raise RuntimeError("LaTeX 安装超时，请检查网络连接后再试。") from None
    except (
        OSError,
        httpx.HTTPError,
        subprocess.SubprocessError,
        tarfile.TarError,
        zipfile.BadZipFile,
        KeyError,
    ):
        raise RuntimeError("LaTeX (Tectonic) 安装失败，请检查网络、目录权限和磁盘空间。") from None
