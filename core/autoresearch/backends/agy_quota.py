"""Read Antigravity's subscription windows without sending a prompt."""

import asyncio
import json
import subprocess
from tempfile import TemporaryDirectory

from . import cli_utils
from .agy_cli import AgyCLI


def quota_groups(payload: dict) -> dict[str, float]:
    """Keep only the minimum remaining percentage in each known model pool."""
    if not isinstance(payload, dict) or payload.get("status") not in (None, "SUCCESS"):
        return {}
    command = payload.get("command", payload)
    if not isinstance(command, dict):
        return {}
    data = command.get("data", command)
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return {}
    result = {}
    for group in groups:
        buckets = group.get("buckets") if isinstance(group, dict) else None
        if not isinstance(buckets, list) or not buckets:
            continue
        if not all(isinstance(b, dict) for b in buckets):
            continue
        ids = {str(b.get("id", "")).split("-")[0] for b in buckets}
        if len(ids) != 1 or not ids.issubset({"gemini", "3p"}):
            continue
        pool = ids.pop()
        fractions = [b.get("remaining_fraction") for b in buckets]
        if all(type(n) in (int, float) and 0 <= n <= 1 for n in fractions):
            result[pool] = min(result.get(pool, 100), round(100 * min(fractions), 6))
    return result


async def read_groups(cli: AgyCLI) -> dict[str, float]:
    if cli.auth_mode != "subscription":
        return {}
    try:
        with TemporaryDirectory(prefix="ar-agy-usage-") as cwd:
            proc = await asyncio.create_subprocess_exec(
                *cli_utils.argv(cli.binary, "usage", "--json"),
                env=cli.environment(),
                cwd=cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
                return quota_groups(json.loads(stdout)) if proc.returncode == 0 else {}
            finally:
                await cli_utils._stop(proc)
    except (OSError, ValueError, TimeoutError):
        return {}


async def agy_remaining(cli: AgyCLI, model: str) -> float | None:
    groups = await read_groups(cli)
    if model.lower().startswith("gemini-"):
        return groups.get("gemini")
    if model.lower().startswith(("claude-", "gpt-")):
        return groups.get("3p")
    return None
