"""Machine preferences are deliberately separate from the portable project API."""

from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Response
from filelock import FileLock
from pydantic import StrictBool

from .. import config
from ..backends.agy_cli import AgyCLI
from ..backends.agy_models import AgyModel, list_agy_models
from ..backends.codex_cli import CodexCLI
from ..backends.codex_models import CatalogError, CodexModel, list_codex_models
from ..models.common import Record
from ..tools.formal_verifiers import formal_capabilities
from ..tools.latex_runner import detect_latex
from ..tools.latex_setup import install_latex
from ..tools.lean_setup import install_lean
from ..tools.z3_setup import install_z3

router = APIRouter(prefix="/api/system")


@router.get("/doctor")
async def capabilities():
    return await config.doctor()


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
    is_ready = (lambda: bool(detect_latex())) if tool == "latex" else (lambda: formal_capabilities()[tool])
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


@router.put("/config")
def update_preferences(settings: config.MachineConfig) -> config.MachineConfig:
    # Preserve projects opened concurrently while the settings modal was visible.
    # Only the create/open/import endpoints may register a filesystem location.
    path = config.config_path()
    with FileLock(str(path) + ".lock"):
        settings.recent_projects = config.load_config(path).recent_projects
        config._write(settings, path)
    return settings
