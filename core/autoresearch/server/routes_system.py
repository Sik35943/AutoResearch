"""Machine preferences are deliberately separate from the portable project API."""

import asyncio
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from filelock import FileLock
from pydantic import StrictBool

from .. import config
from ..backends.agy_cli import AgyCLI
from ..backends.agy_models import AgyModel, list_agy_models
from ..backends.agy_quota import read_groups
from ..backends.codex_cli import CodexCLI
from ..backends.codex_models import (
    CatalogError,
    CodexModel,
    codex_quota_details,
    list_codex_models,
    remaining_quota,
)
from ..models.common import Record
from ..models.manifest import ModelPolicy
from ..storage.db import atomic_write
from ..tools.formal_verifiers import formal_capabilities
from ..tools.latex_runner import detect_latex
from ..tools.latex_setup import install_latex
from ..tools.lean_setup import install_lean
from ..tools.z3_setup import install_z3

router = APIRouter(prefix="/api/system")


def _defaults_file():
    # Keep preferences outside the project and independent of settings form updates.
    path = config.config_path().with_name("model-defaults.json")
    if path.is_symlink() or any(p.suffix.lower() == ".arproj" for p in path.resolve().parents):
        raise HTTPException(400, "模型偏好必须保存在项目目录之外。")
    return path


@router.get("/model-defaults")
def model_defaults(response: Response) -> ModelPolicy | None:
    response.headers["Cache-Control"] = "no-store"
    path = _defaults_file()
    return ModelPolicy.model_validate_json(path.read_bytes()) if path.is_file() else None


@router.put("/model-defaults")
def save_model_defaults(policy: ModelPolicy) -> ModelPolicy:
    if policy.branch_overrides:
        raise HTTPException(422, "分支模型只适用于当前项目，不能保存为本机默认配置。")
    path = _defaults_file()
    with FileLock(str(path) + ".lock"):
        atomic_write(path, policy.model_dump_json(indent=2).encode())
    return policy


@router.get("/doctor")
async def capabilities():
    return await config.doctor()


@router.get("/quota")
async def quota(response: Response):
    response.headers["Cache-Control"] = "no-store"
    backends = config.load_config().backends
    codex, agy = await asyncio.gather(
        remaining_quota(CodexCLI(**backends.codex_cli.model_dump())),
        read_groups(AgyCLI(**backends.agy_cli.model_dump())),
    )
    return {
        "Codex": codex,
        "Antigravity · Gemini": agy.get("gemini"),
        "Antigravity · Claude / GPT": agy.get("3p"),
    }


@router.get("/subscription")
async def subscription(response: Response, backend: Literal["codex_cli", "agy_cli"]):
    """Read one header badge independently of other providers and dispatch checks."""
    response.headers["Cache-Control"] = "no-store"
    settings = getattr(config.load_config().backends, backend)
    if settings.auth_mode != "subscription":
        return {"subscription": False}
    if backend == "codex_cli":
        details = await codex_quota_details(CodexCLI(**settings.model_dump()))
        return {"subscription": True, **details}
    groups = await read_groups(AgyCLI(**settings.model_dump()))
    return {"subscription": True, "groups": groups}


@router.get("/codex/models")
async def codex_models(response: Response) -> list[CodexModel]:
    response.headers["Cache-Control"] = "no-store"
    cli = CodexCLI(**config.load_config().backends.codex_cli.model_dump())
    try:
        return await list_codex_models(cli)
    except CatalogError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/agy/models")
async def agy_models(response: Response) -> list[AgyModel]:
    response.headers["Cache-Control"] = "no-store"
    cli = AgyCLI(**config.load_config().backends.agy_cli.model_dump())
    try:
        return await list_agy_models(cli)
    except CatalogError as exc:
        raise HTTPException(503, str(exc)) from exc


class InstallRequest(Record):
    confirm: StrictBool


@router.post("/tools/{tool}/install")
def install_tool(
    tool: Literal["lean4", "z3", "latex"],
    body: InstallRequest,
    x_autoresearch_install: str | None = Header(default=None),
):
    if not body.confirm or x_autoresearch_install != "confirm":
        raise HTTPException(403, "需要确认安装。")
    is_ready = (
        (lambda: bool(detect_latex())) if tool == "latex" else (lambda: formal_capabilities()[tool])
    )
    if not is_ready():
        try:
            if tool == "lean4":
                install_lean()
            elif tool == "z3":
                install_z3()
            else:
                install_latex()
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        if not is_ready():
            raise HTTPException(503, "安装后未检测到工具，请检查本机工具目录。")
    return {"installed": True}


@router.get("/config")
def preferences() -> config.MachineConfig:
    return config.load_config()


def _save_preferences(settings: config.MachineConfig):
    # Preserve projects opened concurrently while the settings modal was visible.
    # Only the create/open/import endpoints may register a filesystem location.
    path = config.config_path()
    with FileLock(str(path) + ".lock"):
        settings.recent_projects = config.load_config(path).recent_projects
        config._write(settings, path)


@router.put("/config")
async def update_preferences(
    settings: config.MachineConfig, request: Request
) -> config.MachineConfig:
    await asyncio.to_thread(_save_preferences, settings)
    # Notify on the server loop, keeping the other settings fixed for each run.
    for runner, task, kind in getattr(request.app.state, "jobs", {}).values():
        if kind == "run" and not task.done():
            runner.set_parallel_workers(settings.tools.max_parallel_workers)
    return settings
