"""Physical capsule boundaries and cross-platform, single-root archives."""

import hashlib
import json
import re
import shutil
import stat
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import yaml
from filelock import FileLock

from ..models.common import validate_uri
from ..models.manifest import Manifest, default_cli_timeout
from ..models.tree import BranchNode
from .db import atomic_write, connect, emit, encode_row, stage_write, transaction

DIRECTORIES = (
    "blackboard/L1",
    "blackboard/L2",
    "blackboard/L-Neg",
    "blackboard/want_list",
    "references",
    "branches",
    "artifacts",
    "blobs",
)
RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)")


def portable_text(text: str, root: Path) -> str:
    """Keep diagnostic tracebacks portable without altering URLs or math fractions."""
    for path in {str(root.resolve()), root.resolve().as_posix()}:
        text = text.replace(path + "\\", "capsule://").replace(path + "/", "capsule://")
        text = text.replace(path, "<capsule>")
    text = re.sub(r'capsule://[^\s"\']+', lambda m: m[0].replace("\\", "/"), text)
    text = re.sub(r'(?i)(?<!\w)[a-z]:(?!\\[a-z]+\{)[\\/][^"\'\n]+', "<local-path>", text)
    return re.sub(
        r'(?<![\w:/])/(?:home|Users|tmp|var|usr|private|opt)/[^"\'\n ]+', "<local-path>", text
    )


def resolve_uri(root: Path, uri: str) -> Path:
    path = root.resolve()
    for name in validate_uri(uri).removeprefix("capsule://").split("/"):
        if RESERVED.match(name) or name in (".", ".."):
            raise ValueError("reserved path component")
        path = path / name
        if path.is_symlink() or path.is_junction() or (path.is_file() and path.stat().st_nlink > 1):
            raise ValueError("links inside a capsule are not allowed")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("path outside capsule")
    return path


def to_uri(root: Path, path: Path) -> str:
    uri = "capsule://" + path.absolute().relative_to(root.absolute()).as_posix()
    resolve_uri(root, uri)
    return uri


def manifest_bytes(manifest: Manifest) -> bytes:
    from ..models.v2 import ArchitectureConfig

    data = Manifest.model_validate(manifest.model_dump()).model_dump(mode="json")
    if not data["model_policy"]["branch_overrides"]:
        del data["model_policy"]["branch_overrides"]
    # Keep the legacy schema when the mode can be inferred from the saved seconds.
    if manifest.execution.cli_timeout_mode == default_cli_timeout(
        manifest.execution.branch_timeout_seconds
    ):
        del data["execution"]["cli_timeout_mode"]
    if (
        manifest.schema_version == 1
        and manifest.execution.architecture == ArchitectureConfig(mode="v1_legacy")
    ):
        del data["execution"]["architecture"]
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True).encode()


def load_manifest(root: Path) -> Manifest:
    path = resolve_uri(root, "capsule://manifest.yaml")
    return Manifest.model_validate(yaml.safe_load(path.read_text(encoding="utf8")))


def _check_root(root: Path):
    if root.suffix != ".arproj" or any(p.suffix == ".arproj" for p in root.parents):
        raise ValueError("expected a non-nested .arproj directory")
    validate_uri("capsule://" + root.name)
    if RESERVED.match(root.name):
        raise ValueError("reserved project name")


def create_capsule(root: Path, manifest: Manifest) -> Path:
    root = root.expanduser().resolve()
    _check_root(root)
    data = manifest_bytes(manifest)
    root.mkdir(parents=True, exist_ok=False)
    for name in DIRECTORIES:
        (root / name).mkdir(parents=True)
    atomic_write(root / "manifest.yaml", data)
    with closing(connect(root)) as db:
        emit(db, "PROJECT_CREATED", {"project_id": manifest.project_id})
    return root


def insert_branch(root: Path, db, node: BranchNode) -> None:
    workspace = resolve_uri(root, node.workspace_uri)
    row = encode_row(node.model_dump(mode="json"))
    db.execute(
        f"INSERT INTO branches({','.join(row)}) VALUES({','.join('?' for _ in row)})",
        tuple(row.values()),
    )
    for name in ("scripts", "outputs"):
        (workspace / name).mkdir(parents=True, exist_ok=True)
    stage_write(
        db,
        workspace / "brief.md",
        f"# {node.title}\n\n{node.epistemic_move}\n\n{node.hypothesis}\n".encode(),
    )
    if not (workspace / "notes.md").exists():
        stage_write(db, workspace / "notes.md", b"")
    emit(db, "BRANCH_CREATED", {"title": node.title}, node.id)


def open_capsule(root: Path) -> Manifest:
    root = root.expanduser().resolve()
    _check_root(root)
    if not resolve_uri(root, "capsule://state.sqlite").is_file():
        raise ValueError("missing capsule database")
    for name in (*DIRECTORIES, ".lock"):
        path = resolve_uri(root, "capsule://" + name)
        if name != ".lock":
            path.mkdir(parents=True, exist_ok=True)
    with closing(connect(root)) as db:
        manifest = load_manifest(root)
        if (
            db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("invalid capsule database")
        if not db.execute("SELECT 1 FROM run_state WHERE id=1").fetchone():
            raise ValueError("missing run state")
        for row in db.execute("""
            SELECT workspace_uri FROM branches UNION ALL SELECT file_uri FROM blackboard_cards
            UNION ALL SELECT file_uri FROM want_items UNION ALL SELECT blob_uri FROM blobs
            UNION ALL SELECT file_uri FROM ref_documents
            UNION ALL SELECT repro_script_uri FROM blackboard_cards WHERE repro_script_uri IS NOT NULL
        """):
            resolve_uri(root, row[0])
        for row in db.execute("SELECT artifact_blob_uris_json FROM blackboard_cards"):
            for uri in json.loads(row[0]):
                resolve_uri(root, uri)
        for row in db.execute("SELECT workspace_uri FROM branches"):
            for folder in ("scripts", "outputs"):
                resolve_uri(root, row[0] + "/" + folder).mkdir(parents=True, exist_ok=True)
    return manifest


def sync_capsule(root: Path) -> Manifest:
    from .blackboard_fs import sync_board
    from .references import scan_references

    manifest = open_capsule(root)
    with closing(connect(root)) as db, transaction(db):
        for digest, uri in db.execute("SELECT sha256,blob_uri FROM blobs"):
            if not uri.startswith("capsule://blobs/" + digest + "."):
                raise ValueError("invalid blob URI")
            with resolve_uri(root, uri).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("corrupt blob")
        sync_board(root, db)
        scan_references(root, db)
    return manifest


def pack_capsule(root: Path, destination: Path) -> Path:
    root = root.resolve()
    if destination.resolve().is_relative_to(root) or destination.suffix.lower() != ".zip":
        raise ValueError("export to a .zip outside the capsule")
    with FileLock(resolve_uri(root, "capsule://.lock"), timeout=0):
        sync_capsule(root)
        with closing(connect(root)) as db:
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise RuntimeError("checkpoint busy")
        with ZipFile(destination, "x", compression=ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob("*")):
                if path.name in {".lock", "state.sqlite-shm", "state.sqlite-wal", ".git"} or (
                    path.name.startswith(".ar-tmp-") or ".git" in path.relative_to(root).parts
                ):
                    continue
                to_uri(root, path)
                archive.write(path, path.relative_to(root.parent).as_posix())
    return destination


def unpack_capsule(bundle: Path, workspace: Path) -> Path:
    workspace = workspace.expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=workspace) as tmp, ZipFile(bundle) as archive:
        items = archive.infolist()
        if len(items) > 100000 or sum(i.file_size for i in items) > 16 * 1024**3:
            raise ValueError("bundle too large")
        names = {i.filename.split("/")[0] for i in items}
        if len(names) != 1:
            raise ValueError("bundle must have exactly one root")
        name = names.pop()
        staging = resolve_uri(Path(tmp), "capsule://" + name)
        _check_root(staging)
        target = workspace / name
        if target.exists() or target.is_symlink():
            raise FileExistsError("capsule already exists")
        seen = set()
        for item in items:
            relative = item.filename.removesuffix("/")
            path = resolve_uri(Path(tmp), "capsule://" + relative)
            if (
                stat.S_ISLNK(item.external_attr >> 16)
                or relative.casefold() in seen
                or ".git" in (p.casefold() for p in path.relative_to(staging).parts)
            ):
                raise ValueError("ambiguous or linked archive entry")
            seen.add(relative.casefold())
            if item.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, path.open("xb") as output:
                    shutil.copyfileobj(source, output)
        sync_capsule(staging)
        staging.rename(target)
        return target
