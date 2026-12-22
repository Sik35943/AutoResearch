"""Read the public picker catalog over an ephemeral Codex app-server stdio session."""

import asyncio
import json
import shutil
import subprocess
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ValidationError

from ..models.manifest import CODEX_EFFORTS, CodexEffort, ModelPinSpec
from . import cli_utils
from .codex_cli import CodexCLI


class CodexModel(BaseModel):
    model: str
    display_name: str
    is_default: bool
    efforts: list[CodexEffort]


class CatalogError(Exception):
    """User-facing error. Never return raw CLI diagnostics or account data."""


def _command(binary: str) -> list[str]:
    args = ("app-server", "--listen", "stdio://")
    cmd = cli_utils.argv(binary, *args)
    # npm's PowerShell shim buffers piped input until EOF. The interactive
    # initialize/list exchange needs the JS entry point behind that same shim.
    if cmd[0] == "powershell" and Path(cmd[5]).name.lower() == "codex.ps1":
        directory = Path(cmd[5]).parent
        script = directory / "node_modules/@openai/codex/bin/codex.js"
        node = directory / "node.exe"
        executable = str(node) if node.is_file() else shutil.which("node")
        if script.is_file() and executable:
            return [executable, str(script), *args]
    return cmd


def _model(item: dict) -> CodexModel | None:
    if not isinstance(item, dict) or item.get("hidden"):
        return None
    identifier = item.get("model") or item.get("id")
    try:
        pin = ModelPinSpec(backend="codex_cli", model=identifier)
    except ValidationError:
        return None
    efforts = []
    for entry in item.get("supportedReasoningEfforts") or []:
        effort = entry.get("reasoningEffort") if isinstance(entry, dict) else entry
        if effort in CODEX_EFFORTS and effort not in efforts:
            efforts.append(effort)
    name = item.get("displayName")
    return CodexModel(
        model=pin.model,
        display_name=name if isinstance(name, str) and name else pin.model,
        is_default=item.get("isDefault") is True,
        efforts=efforts,
    )


async def _read_catalog(proc, *, quota=False):
    async def send(method, params, request_id=None):
        message = {"method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        proc.stdin.write(json.dumps(message).encode() + b"\n")
        await proc.stdin.drain()

    async def response(request_id):
        while line := await proc.stdout.readline():
            message = json.loads(line)
            if (
                not isinstance(message, dict)
                or message.get("id") != request_id
                or "method" in message
            ):
                continue
            if "error" in message or not isinstance(message.get("result"), dict):
                raise CatalogError("Codex 未返回模型列表，请检查登录和后端配置。")
            return message["result"]
        raise CatalogError("Codex 提前退出，请检查 CLI 版本和登录状态。")

    await send(
        "initialize",
        {"clientInfo": {"name": "autoresearch", "title": "AutoResearch", "version": "0.3.0"}},
        1,
    )
    await response(1)
    await send("initialized", {})
    if quota:
        await send("account/rateLimits/read", {}, 2)
        return _quota_details(await response(2))
    models = {}
    seen = set()
    params = {"limit": 100, "includeHidden": False}
    for request_id in range(2, 22):
        await send("model/list", params, request_id)
        result = await response(request_id)
        if not isinstance(result.get("data"), list):
            raise CatalogError("无法识别当前 Codex 的模型列表格式。")
        for entry in result["data"]:
            if model := _model(entry):
                models.setdefault(model.model, model)
        cursor = result.get("nextCursor")
        if not cursor:
            return list(models.values())
        if not isinstance(cursor, str) or cursor in seen:
            break
        seen.add(cursor)
        params["cursor"] = cursor
    raise CatalogError("模型列表分页异常，请重新获取。")


def _remaining(result: dict) -> float | None:
    """Only the standard Codex windows, never another product's credits."""
    limits = result.get("rateLimits") or {}
    if not isinstance(limits, dict):
        return None
    if result.get("ordinaryUsageAllowed") is False or limits.get("spendControlReached"):
        return 0
    windows = [limits.get(name) for name in ("primary", "secondary")]
    used = [w.get("usedPercent") for w in windows if isinstance(w, dict)]
    if not used or not all(type(x) in (float, int) and 0 <= x <= 100 for x in used):
        return None
    return 100 - max(used)


async def list_codex_models(cli: CodexCLI, timeout: float = 12) -> list[CodexModel]:
    return await _query(cli, timeout, quota=False)


def _quota_details(result: dict) -> dict:
    """Expose only standard usage windows, without account or billing metadata."""
    remaining = _remaining(result)
    windows = []
    limits = result.get("rateLimits") or {}
    if isinstance(limits, dict):
        for name in ("primary", "secondary"):
            window = limits.get(name)
            if not isinstance(window, dict):
                continue
            used = window.get("usedPercent")
            if type(used) not in (int, float) or not 0 <= used <= 100:
                continue
            minutes = window.get("windowDurationMins")
            reset = window.get("resetsAt")
            windows.append(
                {
                    "name": name,
                    "remaining": 100 - used,
                    "minutes": minutes if type(minutes) is int and minutes > 0 else None,
                    "resets_at": reset if type(reset) is int and 0 < reset < 253402300800 else None,
                }
            )
    return {"remaining": remaining, "windows": windows}


async def codex_quota_details(cli: CodexCLI) -> dict:
    if cli.auth_mode != "subscription":
        return {"remaining": None, "windows": []}
    try:
        return await _query(cli, 12, quota=True)
    except CatalogError:
        return {"remaining": None, "windows": []}


async def remaining_quota(cli: CodexCLI) -> float | None:
    return (await codex_quota_details(cli))["remaining"]


async def _query(cli, timeout, *, quota):
    try:
        with TemporaryDirectory(prefix="ar-catalog-") as tmp:
            proc = await asyncio.create_subprocess_exec(
                *_command(cli.binary),
                cwd=tmp,
                env=cli.environment(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                limit=4 * 1024 * 1024,
            )
            try:
                async with asyncio.timeout(timeout):
                    return await _read_catalog(proc, quota=quota)
            finally:
                proc.stdin.close()
                with suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), 0.6)
                if proc.returncode is None:
                    await cli_utils._stop(proc)
    except TimeoutError:
        raise CatalogError("获取模型超时，请检查 Codex 连接后重试。") from None
    except FileNotFoundError:
        raise CatalogError("找不到 Codex CLI，请检查系统设置中的可执行文件。") from None
    except (ValueError, OSError, TypeError):
        raise CatalogError("无法读取 Codex 模型列表，请检查 CLI 配置。") from None
