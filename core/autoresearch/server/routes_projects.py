"""Capsule registration, transfer and reference management for the local launcher."""

import json
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import yaml
from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import FileResponse
from filelock import FileLock, Timeout
from pydantic import Field, ValidationError
from starlette.background import BackgroundTask

from .. import config
from ..engine.activity import usage_summary
from ..models.common import Record, Text
from ..models.manifest import Execution, Manifest, ModelPolicy, Problem
from ..storage.capsule import (
    create_capsule,
    load_manifest,
    pack_capsule,
    resolve_uri,
    sync_capsule,
    unpack_capsule,
)
from ..storage.db import connect, emit, state, transaction
from ..storage.references import SUPPORTED, scan_references, search_references

router = APIRouter(prefix="/api/projects")
_READ_ERRORS = (OSError, ValueError, sqlite3.Error, yaml.YAMLError)


class NewProject(Record):
    name: Text
    problem: Problem
    model_policy: ModelPolicy
    execution: Execution = Field(default_factory=Execution)


class OpenProject(Record):
    path: Path


def _identity(root: Path, requested_id: str | None = None) -> str | None:
    """Check manifest against the immutable creation event when present."""
    if root.suffix != ".arproj" or root.is_symlink() or root.is_junction():
        raise ValueError("Invalid capsule location")
    project_id = load_manifest(root).project_id
    if requested_id is not None and project_id != requested_id:
        # Looking up one project should not open unrelated databases or WALs.
        return None
    path = resolve_uri(root, "capsule://state.sqlite")
    if not path.is_file():
        raise ValueError("Missing project database")
    for name in ("state.sqlite-shm", "state.sqlite-wal"):
        resolve_uri(root, "capsule://" + name)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        created = db.execute(
            "SELECT payload_json FROM events WHERE event_type='PROJECT_CREATED' ORDER BY seq LIMIT 1"
        ).fetchone()
    if created:
        event = json.loads(created[0])
        if not isinstance(event, dict) or event.get("project_id") != project_id:
            raise ValueError("Project ID differs from its creation event")
    return project_id


def _registered(requested_id: str | None = None) -> dict[str, Path]:
    projects = {}
    for item in config.load_config().recent_projects:
        root = item.path
        try:
            project_id = _identity(root, requested_id)
        except _READ_ERRORS:
            # A disconnected drive must not prevent unrelated projects from opening.
            continue
        if project_id is None:
            continue
        if project_id in projects and projects[project_id] != root:
            raise HTTPException(409, "Multiple local copies of the same project ID")
        projects[project_id] = root
    return projects


def resolve_project(project_id: str) -> Path:
    root = _registered(project_id).get(project_id)
    if root is None:
        raise HTTPException(404, "Unknown project")
    return root


def project_info(root: Path) -> dict:
    with closing(connect(root)) as db:
        db.execute("BEGIN")
        counts = db.execute("""SELECT (SELECT count(*) FROM branches) AS branches,
                    (SELECT count(*) FROM blackboard_cards) AS cards,
                    (SELECT count(*) FROM ref_documents) AS "references" """).fetchone()
        return {
            **load_manifest(root).model_dump(mode="json"),
            "path": str(root),
            "run_state": state(db),
            "counts": dict(counts),
            "usage": usage_summary(db),
        }


@router.get("")
def list_projects():
    return [project_info(root) for root in _registered().values()]


def _check_identity(root: Path):
    project_id = _identity(root)
    other = _registered(project_id).get(project_id)
    if other is not None and other != root:
        raise HTTPException(409, "This project ID is already open at a different location")


def _register(root: Path) -> dict:
    info = project_info(root)
    config.register_project(root)
    return info


@router.post("", status_code=201)
def create(body: NewProject):
    if body.model_policy.branch_overrides:
        raise HTTPException(422, "请在项目建立分支后再指定分支模型。")
    workspace = config.load_config().default_workspace_dir
    slug = re.sub(r"[^\w.-]+", "-", body.name.strip()).strip(".-")[:100]
    if not slug:
        raise HTTPException(422, "A project name must contain letters or numbers")
    try:
        root = resolve_uri(workspace, "capsule://" + slug + ".arproj")
        create_capsule(root, Manifest(**body.model_dump()))
    except ValidationError as exc:
        detail = exc.errors(include_input=False)[0]["msg"].removeprefix("Value error, ")
        raise HTTPException(422, detail) from exc
    except FileExistsError as exc:
        raise HTTPException(409, "A project folder with this name already exists") from exc
    except ValueError as exc:
        raise HTTPException(422, "Invalid project name") from exc
    return _register(root)


@router.post("/open")
def open_project(body: OpenProject):
    root = body.path.expanduser().resolve()
    if not root.is_dir():
        raise HTTPException(404, "Project folder not found")
    try:
        with FileLock(str(config.config_path()) + ".open.lock"):
            _check_identity(root)
            with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0):
                sync_capsule(root)
            return _register(root)
    except Timeout as exc:
        raise HTTPException(409, "Project is busy") from exc
    except _READ_ERRORS as exc:
        raise HTTPException(422, "Invalid or unreadable capsule") from exc


@router.post("/import", status_code=201)
def import_project(file: UploadFile):
    workspace = config.load_config().default_workspace_dir
    workspace.mkdir(parents=True, exist_ok=True)
    try:
        # Stage in the destination filesystem. Check IDs before publishing any directory.
        with TemporaryDirectory(dir=workspace) as tmp:
            bundle = Path(tmp) / "bundle.zip"
            with bundle.open("xb") as out:
                shutil.copyfileobj(file.file, out)
            staging = unpack_capsule(bundle, Path(tmp))
            target = workspace / staging.name
            with FileLock(str(config.config_path()) + ".open.lock"):
                if target.exists() or target.is_symlink():
                    raise HTTPException(409, "A folder already exists at the import location")
                _check_identity(staging)
                staging.rename(target)
                return _register(target)
    except (*_READ_ERRORS, BadZipFile, RuntimeError) as exc:
        raise HTTPException(422, "Invalid or unreadable bundle") from exc


@router.post("/{project_id}/pack")
def pack_project(project_id: str):
    root = resolve_project(project_id)
    tmp = TemporaryDirectory()
    try:
        path = pack_capsule(root, Path(tmp.name) / "bundle.zip")
        return FileResponse(
            path,
            media_type="application/zip",
            filename=root.name + ".zip",
            background=BackgroundTask(tmp.cleanup),
        )
    except Timeout as exc:
        tmp.cleanup()
        raise HTTPException(409, "Pause the active run before exporting") from exc
    except BaseException:
        tmp.cleanup()
        raise


@router.get("/{project_id}/references")
def references(project_id: str, q: str = ""):
    root = resolve_project(project_id)
    with closing(connect(root)) as db, transaction(db):
        documents = scan_references(root, db)
        return {"documents": documents, "hits": search_references(db, q)}


@router.post("/{project_id}/references/upload", status_code=201)
def upload(project_id: str, file: UploadFile):
    root = resolve_project(project_id)
    name = file.filename or ""
    if "/" in name or "\\" in name or Path(name).suffix.lower() not in SUPPORTED:
        raise HTTPException(422, "Expected a PDF, TXT, Markdown or TeX filename")
    try:
        path = resolve_uri(root, "capsule://references/" + name)
        with (
            FileLock(resolve_uri(root, "capsule://.lock"), timeout=0),
            closing(connect(root)) as db,
        ):
            created = False
            try:
                with transaction(db):
                    with path.open("xb") as output:
                        created = True
                        shutil.copyfileobj(file.file, output)
                    documents = scan_references(root, db)
                    emit(db, "REFERENCE_INDEXED", {"filename": name})
            except BaseException:
                if created:
                    path.unlink(missing_ok=True)
                raise
    except Timeout as exc:
        raise HTTPException(409, "Project is busy") from exc
    except FileExistsError as exc:
        raise HTTPException(409, "A reference with this name already exists") from exc
    except ValueError as exc:
        raise HTTPException(422, "Invalid document or filename") from exc
    return {"documents": documents, "hits": []}
