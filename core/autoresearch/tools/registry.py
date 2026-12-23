"""Shared, typed tool requests for CLI and HTTP agents."""

import asyncio
import shutil
from pathlib import Path
from typing import Literal

from ..config import MachineConfig
from ..models.common import Record, Text
from ..models.manifest import Execution
from .exa_credentials import resolve_exa_credential
from .exa_search import exa_search
from .formal_verifiers import formal_capabilities, verify_formal
from .latex_runner import compile_latex, detect_latex
from .latex_setup import latex_installable
from .lean_setup import lean_installable
from .python_sandbox import run_python
from .ref_search import ref_search
from .z3_setup import z3_installable


class ToolCall(Record):
    name: Literal[
        "python_sandbox", "exa_search", "local_references", "lean4", "z3", "latex_compile"
    ]
    input: Text


def tool_manifest(config: MachineConfig):
    docker = bool(shutil.which("docker"))
    latex = detect_latex()
    exa = resolve_exa_credential(config.tools.exa_api_key_env)
    return {
        "python_sandbox": config.tools.sandbox_mode == "local_venv" or docker,
        "sandbox_mode": config.tools.sandbox_mode,
        "docker": docker,
        "exa": bool(exa.key),
        "exa_status": exa.status,
        "exa_source": exa.source,
        "local_references": True,
        "latex": bool(latex),
        "latex_compiler": Path(latex).name if latex else None,
        "lake": bool(shutil.which("lake")),
        "lean4_installable": lean_installable(),
        "z3_installable": z3_installable(),
        "latex_installable": latex_installable(),
        **formal_capabilities(),
    }


def allowed_tools(config: MachineConfig, execution: Execution, role: str) -> list[str]:
    caps = tool_manifest(config)
    allowed = {
        "literature": [],
        "director": ["exa_search", "local_references"],
        "scope_lead": ["exa_search", "local_references"],
        "manuscript": ["latex_compile", "local_references"],
        "critic": ["python_sandbox", "z3", "lean4"],
    }.get(role, ["python_sandbox", "exa_search", "local_references", "lean4", "z3"])
    keys = {"exa_search": "exa", "latex_compile": "latex"}
    return [
        name
        for name in allowed
        if getattr(execution.enabled_tools, name) is not False and caps.get(keys.get(name, name))
    ]


async def run_blocking(function, *args, **kwargs):
    """Don't release the capsule lock while a cancelled worker still writes files."""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


async def use_tool(
    call: ToolCall,
    *,
    root: Path,
    role: str,
    branch_id: str | None,
    workdir: Path,
    config: MachineConfig,
    execution: Execution,
) -> dict:
    if call.name not in allowed_tools(config, execution, role):
        raise ValueError("Unavailable tool: " + call.name)
    timeout = execution.sandbox_timeout_seconds
    if call.name == "python_sandbox":
        if not branch_id:
            raise ValueError("probe requires a branch")
        result = await run_blocking(
            run_python,
            root,
            branch_id,
            call.input,
            timeout_seconds=timeout,
            memory_mb=execution.sandbox_memory_mb,
            sandbox_mode=config.tools.sandbox_mode,
            docker_image=config.tools.docker_image,
        )
        return result.model_dump(mode="json")
    if call.name == "exa_search":
        return await exa_search(call.input, api_key_env=config.tools.exa_api_key_env)
    if call.name == "local_references":
        return {"results": await run_blocking(ref_search, root, call.input)}
    if call.name == "latex_compile":
        from ..storage.db import atomic_write

        atomic_write(workdir / "main.tex", call.input.encode())
        return await run_blocking(compile_latex, workdir, timeout)
    return await run_blocking(verify_formal, workdir, call.name, call.input, timeout)
