"""Argument-vector CLI execution shared by the two subscription adapters."""

import asyncio
import json
import os
import re
import shutil
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from time import monotonic

import psutil

from .base import (
    AgentInvocation,
    BackendError,
    BackendErrorKind,
    ModelPinSpec,
    check_pin,
    classify_error,
)

Stream = Callable[[dict], Awaitable[None]]


def _default_binary(binary: str) -> str | None:
    if binary != "agy" or "/" in binary or "\\" in binary:
        return None
    candidates = (
        [Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"]
        if os.name == "nt"
        else [Path.home() / ".local" / "bin" / "agy"]
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def resolve_command(binary: str) -> list[str]:
    resolved = shutil.which(binary)
    if not resolved and os.name == "nt" and not Path(binary).suffix:
        resolved = shutil.which(binary + ".ps1")
    if not resolved:
        resolved = _default_binary(binary)
    if not resolved:
        raise FileNotFoundError(f"{binary} is not on PATH")
    if os.name == "nt":
        path = Path(resolved)
        if path.suffix.lower() in {".cmd", ".bat"}:
            # npm installs both. Use the PowerShell shim to avoid cmd.exe reparsing.
            if path.with_suffix(".ps1").is_file():
                path = path.with_suffix(".ps1")
            else:
                return ["cmd.exe", "/d", "/v:off", "/c", resolved]
        if path.suffix.lower() == ".ps1":
            return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
    return [resolved]


def argv(binary: str, *args: str) -> list[str]:
    command = resolve_command(binary)
    if command[0] == "cmd.exe" and any(
        re.search(r'[&|<>^%!"()\r\n]', arg) for arg in [command[-1], *args]
    ):
        raise ValueError("Unsafe batch argument. Configure a native executable or PowerShell shim.")
    return [*command, *args]


def environment(auth_mode: str, *keys: str) -> dict[str, str]:
    env = os.environ.copy()
    if auth_mode == "subscription":
        for key in keys:
            env.pop(key, None)
    elif auth_mode != "api_key":
        raise ValueError("unsupported CLI auth mode")
    return env


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        # npm shims can leave their model process alive when only the wrapper dies.
        with suppress(psutil.Error):
            descendants = psutil.Process(proc.pid).children(recursive=True)
            for child in reversed(descendants):
                with suppress(psutil.Error):
                    child.kill()
        with suppress(ProcessLookupError):
            proc.kill()
    await proc.wait()


async def probe(binary: str, flag: str, env: dict) -> tuple[bool, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv(binary, flag),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), timeout=8)
            return proc.returncode == 0, output.decode("utf-8", "replace").strip()
        finally:
            await _stop(proc)
    except (OSError, ValueError, TimeoutError) as exc:
        return False, str(exc) or "CLI probe timed out"


def _validate_event(spec: ModelPinSpec, event: dict, line: str) -> None:
    result = event.get("result") if isinstance(event.get("result"), dict) else None
    if (
        event.get("error")
        or event.get("type") in {"error", "turn.failed", "response.failed"}
        or (event.get("status") not in {None, "SUCCESS"})
        or (
            result is not None
            and (result.get("error") or result.get("status") not in {None, "SUCCESS"})
        )
    ):
        message = (result.get("error") if result else None) or event.get("error") or line
        text = message if isinstance(message, str) else json.dumps(message, ensure_ascii=False)
        kind = classify_error(text) or BackendErrorKind.SUBPROCESS_FAILED
        raise BackendError(kind, text[:2000], spec.backend, spec.model)
    item = event.get("item")
    child = (
        item
        if isinstance(item, dict) and item.get("type") in {"collab_tool_call", "agent_spawn"}
        else None
    )
    step = event.get("step_update")
    group = step.get("subagent_info") if isinstance(step, dict) else None
    children = group.get("subagents") if isinstance(group, dict) else None
    if not isinstance(children, list):
        children = []
    for report in (event, event.get("response"), event.get("init"), result, child, *children):
        if not isinstance(report, dict):
            continue
        if "model" in report:
            check_pin(spec, spec.backend, report["model"])
        for effort_key in ("reasoning_effort", "effort", "reasoningEffort"):
            if (
                spec.reasoning_effort
                and report.get(effort_key, spec.reasoning_effort) != spec.reasoning_effort
            ):
                raise BackendError(
                    BackendErrorKind.MODEL_UNAVAILABLE,
                    "CLI reasoning effort differs from project pin",
                    spec.backend,
                    spec.model,
                )


async def execute(
    command: list[str],
    env: dict,
    spec: ModelPinSpec,
    req: AgentInvocation,
    prompt: str,
    on_stream: Stream | None,
) -> tuple[str, list[dict], float]:
    """Consume stdout and stderr concurrently, abandoning the invocation on the first error."""
    started = monotonic()
    stderr = ""
    stdout = []
    events = []
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            env=env,
            cwd=req.workdir,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=8 * 1024 * 1024,
        )
    except OSError as exc:
        raise BackendError(
            BackendErrorKind.SUBPROCESS_FAILED, str(exc), spec.backend, spec.model
        ) from exc

    async def feed():
        with suppress(BrokenPipeError, ConnectionResetError):
            proc.stdin.write(prompt.encode("utf-8"))
            await proc.stdin.drain()
            proc.stdin.close()
            await proc.stdin.wait_closed()

    async def diagnostics():
        nonlocal stderr
        while chunk := await proc.stderr.read(4096):
            stderr = (stderr + chunk.decode("utf-8", "replace"))[-4096:]
            if kind := classify_error(stderr):
                raise BackendError(kind, stderr.strip(), spec.backend, spec.model)

    idle = req.cli_timeout_mode == "idle"
    loop = asyncio.get_running_loop()
    watchdog = asyncio.timeout(None if req.cli_timeout_mode == "unlimited" else req.timeout_seconds)

    async def output():
        async for chunk in proc.stdout:
            line = chunk.decode("utf-8", "replace")
            if spec.backend == "agy_cli":
                stdout.append(line)
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                if kind := classify_error(line):
                    raise BackendError(kind, line.strip(), spec.backend, spec.model) from None
                continue
            if isinstance(event, dict):
                _validate_event(spec, event, line)
                # Ignore stderr chatter, non-JSON lines and transport keepalives.
                if idle and (
                    event.get("type")
                    in (
                        "thread.started",
                        "turn.started",
                        "item.started",
                        "item.updated",
                        "item.completed",
                        "turn.completed",
                    )
                    or event.get("event") in ("init", "step_update", "result")
                ):
                    watchdog.reschedule(loop.time() + req.timeout_seconds)
                events.append(event)
                if on_stream:
                    await on_stream(event)

    tasks = [asyncio.create_task(coro()) for coro in (feed, diagnostics, output, proc.wait)]
    try:
        async with watchdog:
            await asyncio.gather(*tasks)
        if proc.returncode:
            details = (
                stderr.strip() or "".join(stdout)[-2000:] or f"CLI exit code {proc.returncode}"
            )
            raise BackendError(
                classify_error(details) or BackendErrorKind.SUBPROCESS_FAILED,
                details,
                spec.backend,
                spec.model,
            )
    except (TimeoutError, ValueError, OSError, BackendError) as exc:
        await _stop(proc)
        if isinstance(exc, BackendError):
            kind, message = exc.kind, str(exc)
        elif isinstance(exc, TimeoutError):
            kind = BackendErrorKind.TIMEOUT
            message = (
                f"CLI idle timeout after {req.timeout_seconds}s without activity"
                if idle
                else f"CLI timeout after {req.timeout_seconds}s"
            )
        else:
            kind, message = BackendErrorKind.SUBPROCESS_FAILED, str(exc)
        raise BackendError(
            kind, message, spec.backend, spec.model, stderr=stderr, exit_code=proc.returncode
        ) from exc
    finally:
        await _stop(proc)
        await asyncio.gather(*tasks, return_exceptions=True)
    return "".join(stdout), events, monotonic() - started
