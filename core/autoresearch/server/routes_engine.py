import asyncio
from contextlib import closing

from fastapi import APIRouter, HTTPException, Request
from filelock import FileLock
from pydantic import Field, PositiveFloat, PositiveInt, StrictBool

from ..engine.guardrails import bump_policy_version, checkpoint, clean, get_checkpoint
from ..engine.runner import Runner, budget_completed, request_pause
from ..models.common import Record
from ..models.manifest import CliTimeoutMode, ModelPolicy, RoleOverrides
from ..models.tree import research_role
from ..storage.capsule import load_manifest, manifest_bytes, resolve_uri
from ..storage.db import connect, emit, stage_write, state, transaction, utcnow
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
    jobs[project_id] = (runner, task, kind)
    await asyncio.sleep(0)
    return {"accepted": True, "task": kind}


class Limits(Record):
    max_iterations: PositiveInt | None
    max_wall_hours: PositiveFloat | None
    codex_reserve_percent: int = Field(ge=0, le=99)
    agy_reserve_percent: int = Field(default=0, ge=0, le=99)
    branch_timeout_seconds: PositiveInt
    cli_timeout_mode: CliTimeoutMode = "unlimited"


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
        saved = Limits.model_validate(
            manifest.execution.model_dump(include=set(Limits.model_fields))
        )
        emit(db, "BUDGET_UPDATED", saved.model_dump())
    return saved


class ModelChange(Record):
    expected: ModelPolicy
    policy: ModelPolicy
    restart: StrictBool = False


def _save_policy(root, db, change, active=None):
    manifest = load_manifest(root)
    previous = manifest.model_policy
    saved = get_checkpoint(db, "policy")
    if (
        previous != change.expected
        or (active is not None and active.manifest.model_policy != previous)
        or (saved is not None and ModelPolicy.model_validate(saved) != previous)
    ):
        raise HTTPException(409, "模型配置与当前项目或检查点不一致，请刷新后核对。")
    if change.policy == previous:
        raise HTTPException(422, "请选择与当前配置不同的模型或推理强度。")
    if active is not None and state(db)["status"] not in {"RUNNING", "INITIALIZING", "PAUSING"}:
        raise HTTPException(409, "研究状态已改变，请刷新后重试。")
    for bid, overrides in change.policy.branch_overrides.items():
        row = db.execute("SELECT epistemic_move FROM branches WHERE id=?", (bid,)).fetchone()
        if not row or overrides.keys() - {research_role(row[0]), "critic", "harvester"}:
            raise HTTPException(422, f"分支 {bid} 不存在或不支持所选角色，请刷新后核对。")
    # Validate the whole manifest (including persistent effort acceptance criteria)
    # before changing either the durable lock or the running scheduler.
    updated = manifest.model_copy(update={"model_policy": change.policy})
    try:
        data = manifest_bytes(updated)
    except ValueError as exc:
        raise HTTPException(
            422, "该模型配置不适用于此项目。使用 persistent 需要可验证的验收标准。"
        ) from exc
    changes = [
        role
        for role in RoleOverrides.model_fields
        if change.policy.for_role(role) != previous.for_role(role)
    ]
    branches = sorted(
        bid
        for bid in previous.branch_overrides.keys() | change.policy.branch_overrides.keys()
        if previous.branch_overrides.get(bid) != change.policy.branch_overrides.get(bid)
    )
    policy = change.policy.model_dump(mode="json")
    try:
        with transaction(db):
            if get_checkpoint(db, "original_policy") is None:
                checkpoint(db, "original_policy", previous.model_dump(mode="json"))
            checkpoint(db, "policy", policy)
            policy_version = bump_policy_version(db)
            stage_write(db, root / "manifest.yaml", data)
            emit(
                db,
                "MODEL_POLICY_CHANGED",
                {
                    "previous": previous.model_dump(mode="json"),
                    "policy": policy,
                    "policy_version": policy_version,
                    "roles": changes,
                    "branches": branches,
                    "restart": change.restart,
                },
            )
    except OSError as exc:
        # The SQLite outbox commits before manifest.yaml is replaced. Never let
        # an in-flight initialization overwrite that commit with its old policy.
        if get_checkpoint(db, "policy") != policy:
            raise
        if active is not None:
            active.manifest.model_policy = change.policy
            db.execute("UPDATE run_state SET status='PAUSING',updated_at=?", (utcnow(),))
            emit(db, "PAUSE_REQUESTED")
        raise HTTPException(
            503,
            "新模型已写入检查点，但项目文件写入失败。请检查文件占用和磁盘空间，重新打开项目后核对。",
        ) from exc
    if active is not None:
        active.manifest.model_policy = change.policy


@router.put("/{project_id}/model-policy")
async def change_model_policy(project_id: str, change: ModelChange, request: Request):
    root = resolve_project(project_id)
    job = request.app.state.jobs.get(project_id)
    if job is None:
        if change.restart:
            raise HTTPException(409, "当前工作台没有可中断的研究任务。")
        with (
            FileLock(resolve_uri(root, "capsule://.lock"), timeout=0),
            closing(connect(root)) as db,
        ):
            _save_policy(root, db, change)
    else:
        runner, task, kind = job
        active = runner.active_context
        if (
            kind != "run"
            or active is None
            or runner.root != root
            or task.cancelling()
            or get_checkpoint(active.db, "manuscript_pending")
        ):
            raise HTTPException(409, "当前任务无法切换模型，请在研究或暂停状态下操作。")
        # The running project already holds the file lock. Its event loop serializes
        # policy changes with admissions and commits, without a second SQLite writer.
        _save_policy(root, active.db, change, active)
        if change.restart:
            await _interrupt(project_id, request, request_stop=True)
            await _start(project_id, request, "run", resume=True)
    return change.policy


@router.post("/{project_id}/run", status_code=202)
async def run(project_id: str, request: Request, resume: bool = False):
    return await _start(project_id, request, "run", resume)


@router.post("/{project_id}/resume", status_code=202)
async def resume(project_id: str, request: Request):
    return await _start(project_id, request, "run", True)


@router.post("/{project_id}/pause")
async def pause(project_id: str):
    return request_pause(resolve_project(project_id))


@router.post("/{project_id}/interrupt")
async def interrupt(project_id: str, request: Request):
    return await _interrupt(project_id, request)


async def _interrupt(project_id, request, *, request_stop=False):
    job = request.app.state.jobs.get(project_id)
    if not job or job[2] != "run" or job[1].done() or job[1].cancelling():
        raise HTTPException(409, "当前工作台没有可中断的研究任务。")
    runner, task, _ = job
    if request_stop:
        runner.pause()
    with closing(connect(runner.root)) as db:
        if state(db)["status"] != "PAUSING":
            raise HTTPException(409, "请先收尾并暂停。")
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    with closing(connect(runner.root)) as db:
        return state(db)


@router.post("/{project_id}/manuscript", status_code=202)
async def manuscript(project_id: str, request: Request):
    return await _start(project_id, request, "manuscript")
