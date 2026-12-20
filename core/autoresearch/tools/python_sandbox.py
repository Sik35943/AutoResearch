"""Run one reproducible probe in a fresh scratch copy of a branch workspace.

Local mode has resource limits and best-effort Python audit guards. For code
requiring OS-level isolation choose Docker explicitly. Never switch modes.
"""

import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, suppress
from pathlib import Path
from uuid import uuid4

import psutil
from pydantic import BaseModel

from ..storage.blobs import put_blob
from ..storage.capsule import portable_text, resolve_uri
from ..storage.db import atomic_write, connect, emit, stage_write, transaction


class SandboxResult(BaseModel):
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    script_sha256: str
    blobs: list[dict]


WORKER = Path(__file__).with_name("_sandbox_worker.py")
PYTHON_FLAGS = ["-I", "-u", "-B", "-X", "utf8"]
LOG_LIMIT = 65536
OUTPUT_LIMIT = 128 << 20
SCIENCE_ENV = {
    "MPLBACKEND": "Agg",
    "MPL_IGNORE_SYSTEM_FONTS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
}


def _local(work: Path, memory_mb: int):
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LANG") if k in os.environ}
    env.update(SCIENCE_ENV)
    env.update(
        {k: str(work) for k in ("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP", "MPLCONFIGDIR")}
    )
    if getattr(sys, "frozen", False):
        args = ["--sandbox-child"]
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    else:
        args = [*PYTHON_FLAGS, str(WORKER)]
    return [sys.executable, *args, str(memory_mb)], env


def _docker(root: Path, work: Path, memory_mb: int, image: str, name: str):
    docker = shutil.which("docker")
    if not docker:
        raise FileNotFoundError("Docker unavailable")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/@-]*", image):
        raise ValueError("Invalid Docker image")
    board = resolve_uri(root, "capsule://blackboard")
    shutil.copyfile(WORKER, work / "worker.py")
    args = [
        docker,
        "run",
        "--rm",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        f"--memory={memory_mb}m",
        f"--memory-swap={memory_mb}m",
        "--cpus=1",
        "-v",
        f"{work}:/work:rw",
        "-v",
        f"{board}:/blackboard:ro",
        "-w",
        "/work",
        "-e",
        "AR_CONTAINER=1",
        "-e",
        "HOME=/work",
        "-e",
        "TMPDIR=/work",
        "-e",
        "MPLCONFIGDIR=/work",
    ]
    if os.name != "nt":
        args.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
    for key, value in SCIENCE_ENV.items():
        args.extend(["-e", f"{key}={value}"])
    # The host Docker client gets its normal environment. Only the explicit -e
    # arguments above are sent into the container.
    return [*args, image, "python", *PYTHON_FLAGS, "worker.py", str(memory_mb)], None


def _drain(pipe, target: bytearray):
    while chunk := pipe.read(16384):
        target.extend(chunk[: LOG_LIMIT - len(target)])


def _stop(proc):
    if os.name == "nt":
        # Windows venv launchers may have spawned the actual interpreter.
        with suppress(psutil.Error):
            children = psutil.Process(proc.pid).children(recursive=True)
            for child in reversed(children):
                with suppress(psutil.Error):
                    child.kill()
            psutil.wait_procs(children, timeout=1)
        proc.kill()
    else:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def _execute(work, argv, env, timeout_seconds, memory_mb, container):
    data = (bytearray(), bytearray())
    deadline = time.monotonic() + timeout_seconds
    error = ""
    with subprocess.Popen(
        argv,
        cwd=work,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name != "nt",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:
        streams = [
            threading.Thread(target=_drain, args=(pipe, target), daemon=True)
            for pipe, target in zip((proc.stdout, proc.stderr), data, strict=True)
        ]
        for thread in streams:
            thread.start()
        try:
            while proc.poll() is None:
                if time.monotonic() >= deadline:
                    error = "timeout"
                    break
                if not container and sys.platform == "darwin":
                    with suppress(psutil.Error):
                        if psutil.Process(proc.pid).memory_info().rss > memory_mb << 20:
                            error = "memory limit exceeded"
                            break
                time.sleep(0.025)
        finally:
            if proc.poll() is None:
                _stop(proc)
                if container:
                    with suppress(subprocess.SubprocessError, OSError):
                        subprocess.run(
                            [argv[0], "rm", "-f", container],
                            check=False,
                            timeout=5,
                            capture_output=True,
                        )
            for thread in streams:
                thread.join(timeout=1)
    stdout, stderr = (b.decode("utf8", "replace") for b in data)
    if error:
        stderr += f"\nsandbox: {error}"
    return (
        (124 if error == "timeout" else 137 if error else proc.returncode),
        stdout,
        stderr,
        error == "timeout",
    )


def _artifacts(work):
    total = 0
    files = []
    folder = work / "outputs"
    if folder.is_symlink() or folder.is_junction():
        raise ValueError("Unsafe sandbox output directory")
    for path in folder.rglob("*"):
        if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(folder):
            raise ValueError("Unsafe sandbox output link")
        if not path.is_file():
            continue
        if path.stat().st_nlink != 1:
            raise ValueError("Unsafe sandbox output link")
        total += path.stat().st_size
        if total > OUTPUT_LIMIT or len(files) >= 128:
            raise ValueError("Sandbox output limit exceeded")
        files.append(path)
    return sorted(files)


def run_python(
    root: Path,
    branch_id: str,
    script: str,
    *,
    timeout_seconds: int = 120,
    memory_mb: int = 4096,
    sandbox_mode: str = "local_venv",
    docker_image: str = "autoresearch-sandbox:latest",
) -> SandboxResult:
    """Persist the exact script and private logs. Only successful runs yield blobs."""
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", branch_id)
        or memory_mb <= 0
        or timeout_seconds <= 0
        or sandbox_mode not in {"local_venv", "docker"}
    ):
        raise ValueError("Invalid sandbox request")
    root = root.resolve()
    uri = f"capsule://branches/{branch_id}"
    with closing(connect(root)) as db:
        if not db.execute(
            "SELECT 1 FROM branches WHERE id=? AND workspace_uri=?", (branch_id, uri)
        ).fetchone():
            raise ValueError("Unknown branch")
    data = script.encode()
    digest = hashlib.sha256(data).hexdigest()
    script_uri = f"{uri}/scripts/{digest}.py"
    atomic_write(resolve_uri(root, script_uri), data)
    container = "ar-" + uuid4().hex if sandbox_mode == "docker" else None
    with tempfile.TemporaryDirectory(prefix="ar-probe-") as scratch:
        work = Path(scratch).resolve()
        (work / "outputs").mkdir()
        (work / "probe.py").write_bytes(data)
        files = []
        try:
            argv, env = (
                _docker(root, work, memory_mb, docker_image, container)
                if container
                else _local(work, memory_mb)
            )
            code, stdout, stderr, timeout = _execute(
                work, argv, env, timeout_seconds, memory_mb, container
            )
            if code == 0:
                files = _artifacts(work)
        except (OSError, ValueError) as exc:
            code, stdout, stderr, timeout = 125, "", str(exc), False

        def clean(text):
            text = text.replace(str(WORKER), "<sandbox>").replace(str(work), "<scratch>")
            return portable_text(text, root)

        result = SandboxResult(
            exit_code=code,
            stdout=clean(stdout),
            stderr=clean(stderr),
            timed_out=timeout,
            script_sha256=digest,
            blobs=[],
        )
        with closing(connect(root)) as db, transaction(db):
            for path in files:
                output_uri = (
                    f"{uri}/outputs/{digest}/" + path.relative_to(work / "outputs").as_posix()
                )
                content = path.read_bytes()
                stage_write(db, resolve_uri(root, output_uri), content)
                blob = put_blob(root, db, path.name, content, branch_id)
                result.blobs.append(blob)
                emit(db, "BLOB_ADDED", blob, branch_id)
            stage_write(
                db,
                resolve_uri(root, f"{uri}/outputs/{digest}.json"),
                result.model_dump_json().encode(),
            )
            emit(db, "SANDBOX_RUN", dict(result.model_dump(), script_uri=script_uri), branch_id)
        return result
