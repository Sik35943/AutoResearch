"""Resolve Exa credentials locally, without exporting them to child processes."""

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ..config import DEFAULT_EXA_ENV

_MAX_KEY_FILE_BYTES = 16 * 1024


@dataclass(frozen=True)
class ExaCredential:
    status: str
    source: Literal["environment", "exa_mcp"] | None = None
    key: str = field(default="", repr=False)


def _mcp_path() -> Path | None:
    if sys.platform == "win32":
        root = Path(os.getenv("LOCALAPPDATA", ""))
        if root.is_absolute():
            return root / "ExaMCP" / "key.dpapi"
    return None


def _unprotect(blob: bytes) -> str:
    # PowerShell ConvertFrom-SecureString on Windows stores hex-encoded DPAPI data.
    import pywintypes
    import win32crypt
    from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN

    try:
        _, raw = win32crypt.CryptUnprotectData(blob, None, None, None, CRYPTPROTECT_UI_FORBIDDEN)
    except pywintypes.error:
        return ""
    return raw.decode("utf-16-le").strip()


def resolve_exa_credential(env_name: str = DEFAULT_EXA_ENV) -> ExaCredential:
    if key := os.getenv(env_name, "").strip():
        return ExaCredential("configured", "environment", key)

    # A custom variable explicitly selects a different credential. Never substitute
    # another account when that variable is missing.
    missing = ExaCredential(f"disabled (missing {env_name})")
    if env_name != DEFAULT_EXA_ENV or (path := _mcp_path()) is None:
        return missing

    unreadable = ExaCredential("disabled (unreadable Exa MCP key)", "exa_mcp")
    try:
        with path.open("rb") as file:
            data = file.read(_MAX_KEY_FILE_BYTES + 1)
        if not data or len(data) > _MAX_KEY_FILE_BYTES:
            return unreadable
        key = _unprotect(bytes.fromhex(data.decode("utf-8-sig")))
    except FileNotFoundError:
        return missing
    except (ImportError, OSError, ValueError):
        return unreadable
    if not key or not key.isascii() or not key.isprintable():
        return unreadable
    return ExaCredential("configured", "exa_mcp", key)
