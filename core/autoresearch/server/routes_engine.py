import asyncio
from contextlib import closing

from fastapi import APIRouter, HTTPException, Request
from filelock import FileLock
from pydantic import Field, PositiveFloat, PositiveInt

from ..engine.guardrails import clean, get_checkpoint
from ..engine.runner import Runner, budget_completed, request_pause
from ..models.common import Record
from ..storage.capsule import load_manifest, manifest_bytes, resolve_uri
from ..storage.db import connect, emit, stage_write, state, transaction
from .routes_projects import resolve_project

router = APIRouter(prefix="/api/projects")


async def _start(project_id, request, kind, resume=False):
    root = resolve_project(project_id)
    jobs = request.app.state.jobs
    if project_id in jobs:
        raise HTTPException(409, "A task is already running")
    with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0), closing(connect(root)) as db:
        status = state(db)["status"]
        if kind == "run" and status == "COMPLETED" and not (resume and budget_completed(db)):
            raise HTTPException(409, "Run is complete")
        if status == "PAUSED_ON_ERROR" and kind != "run":
            raise HTTPException(409, "Resume from checkpoint first")
        if kind == "run" and status in {"PAUSED_ON_ERROR", "PAUSED"} and not resume:
            raise HTTPException(409, "Explicit resume required")
    runner = Runner(root, backend=request.app.state.backend)

    async def execute():
        try:
            if kind == "run":
                await runner.run(resume=resume)
            else:
                await runner.manuscript()
        except Exception as error:  # noqa: BLE001 - surface startup failures to subscribers
            with closing(connect(root)) as db:
                emit(db, "TASK_FAILED", {"message": clean(str(error), root, runner.config)[:500]})
        finally:
            jobs.pop(project_id, None)

    task = asyncio.create_task(execute())
    jobs[project_id] = (root, task, kind)
    await asyncio.sleep(0)
    return {"accepted": True, "task": kind}


class Limits(Record):
    max_iterations: PositiveInt | None
    max_wall_hours: PositiveFloat | None
    codex_reserve_percent: int = Field(ge=0, le=99)
    agy_reserve_percent: int = Field(default=0, ge=0, le=99)
    branch_timeout_seconds: PositiveInt


@router.put("/{project_id}/budget")
def change_budget(project_id: str, limits: Limits):
    root = resolve_project(project_id)
    with (
        FileLock(resolve_uri(root, "capsule://.lock"), timeout=0),
        closing(connect(root)) as db,
        transaction(db),
    ):
        if (
            limits.max_iterations is not None and limits.max_iterations <= state(db)["iteration"]
        ) or (
            limits.max_wall_hours is not None
            and limits.max_wall_hours * 3600 <= get_checkpoint(db, "elapsed", 0)
        ):
            raise HTTPException(422, "新上限必须大于已用迭代次数和累计运行时间。")
        manifest = load_manifest(root)
        for key, value in limits.model_dump(exclude_unset=True).items():
            setattr(manifest.execution, key, value)
        stage_write(db, root / "manifest.yaml", manifest_bytes(manifest))
        emit(db, "BUDGET_UPDATED", limits.model_dump())
    return limits


@router.post("/{project_id}/run", status_code=202)
async def run(project_id: str, request: Request, resume: bool = False):
    return await _start(project_id, request, "run", resume)


@router.post("/{project_id}/resume", status_code=202)
async def resume(project_id: str, request: Request):
    return await _start(project_id, request, "run", True)


@router.post("/{project_id}/pause")
async def pause(project_id: str):
    return request_pause(resolve_project(project_id))


@router.post("/{project_id}/manuscript", status_code=202)
async def manuscript(project_id: str, request: Request):
    return await _start(project_id, request, "manuscript")
