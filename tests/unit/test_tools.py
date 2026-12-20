"""Exercise the real scientific interpreter and its capsule boundary."""

from contextlib import closing
from hashlib import sha256
from time import monotonic
from uuid import uuid4

import psutil
import pytest

from autoresearch.models.tree import BranchNode
from autoresearch.storage.capsule import insert_branch, resolve_uri
from autoresearch.storage.db import connect, transaction
from autoresearch.tools.python_sandbox import run_python


@pytest.fixture
def probe(capsule):
    node = BranchNode(
        id="B-001",
        title="Probe",
        epistemic_move="TOY_PROBE",
        niche_tag="example",
        hypothesis="Check a small case.",
    )
    with closing(connect(capsule)) as db, transaction(db):
        insert_branch(capsule, db, node)
    return capsule, node.id


@pytest.mark.parametrize("save", [True, False], ids=["savefig", "open-figure"])
def test_capture_plot_and_script(probe, save):
    root, branch_id = probe
    script = (
        "import matplotlib.pyplot as plt\nplt.plot([0, 1, 2], [0, 1, 4])\nprint('probe complete')\n"
    )
    if save:
        script += "plt.savefig('outputs/curve.png')\nplt.close()\n"
    result = run_python(root, branch_id, script)
    assert result.exit_code == 0 and not result.timed_out, result.stderr
    assert "probe complete" in result.stdout
    digest = sha256(script.encode()).hexdigest()
    assert result.script_sha256 == digest
    branch = root / "branches" / branch_id
    assert (branch / "scripts" / f"{digest}.py").read_bytes() == script.encode()
    images = [b for b in result.blobs if b["mime_type"] == "image/png"]
    assert images
    if save:
        assert any(b["filename"] == "curve.png" for b in images)
    with closing(connect(root)) as db:
        for image in images:
            data = resolve_uri(root, image["blob_uri"]).read_bytes()
            assert data.startswith(b"\x89PNG\r\n\x1a\n")
            assert image["sha256"] == sha256(data).hexdigest()
            assert image["source_branch_id"] == branch_id
            row = db.execute("SELECT * FROM blobs WHERE sha256=?", (image["sha256"],)).fetchone()
            assert row["blob_uri"] == image["blob_uri"]
            assert row["byte_size"] == len(data)
    assert list((branch / "outputs").rglob("*.png"))


def test_timeout_reaps_busy_interpreter(probe):
    start = monotonic()
    result = run_python(
        *probe,
        "import os\nprint(os.getpid(), flush=True)\nwhile True: pass\n",
        timeout_seconds=2,
    )
    assert result.timed_out and result.exit_code != 0
    assert monotonic() - start < 15
    assert not psutil.pid_exists(int(result.stdout.strip()))
    assert run_python(*probe, "print(42)").stdout.strip() == "42"


@pytest.mark.parametrize(
    "operation",
    [
        "open('../outside.txt', 'rb')",
        f"open('../{uuid4().hex}', 'xb')",
        "import socket; socket.socket()",
        "import subprocess, sys; subprocess.run([sys.executable, '-V'])",
    ],
    ids=["read", "write", "network", "subprocess"],
)
def test_local_guards_fail_closed(probe, operation):
    result = run_python(*probe, operation)
    assert result.exit_code != 0 and not result.timed_out
    assert "PermissionError" in result.stderr, result.stderr


def test_no_credentials_or_host_paths_in_diagnostics(probe, monkeypatch):
    sentinel = uuid4().hex
    monkeypatch.setenv("OPENAI_API_KEY", sentinel)
    result = run_python(
        *probe,
        "import os\nprint(os.environ.get('OPENAI_API_KEY', 'absent'))\n"
        "raise RuntimeError('expected probe failure')",
    )
    assert result.exit_code != 0
    assert result.stdout.strip() == "absent"
    assert sentinel not in result.stdout + result.stderr
    assert "expected probe failure" in result.stderr
    assert str(probe[0].parent) not in result.stderr
    assert probe[0].parent.as_posix() not in result.stderr


def test_memory_limit_and_no_failed_blobs(probe):
    result = run_python(
        *probe,
        "open('outputs/partial.txt', 'w').write('draft')\n"
        "data = bytearray(256 << 20)\nimport time\ntime.sleep(2)",
        memory_mb=96,
        timeout_seconds=10,
    )
    assert result.exit_code != 0 and not result.timed_out
    assert not result.blobs
    with closing(connect(probe[0])) as db:
        assert db.execute("SELECT count(*) FROM blobs").fetchone()[0] == 0


def test_docker_unavailable_never_runs_locally(probe, monkeypatch):
    monkeypatch.setattr("autoresearch.tools.python_sandbox.shutil.which", lambda _: None)
    result = run_python(*probe, "print('never')", sandbox_mode="docker")
    assert result.exit_code != 0 and not result.stdout
    assert "Docker unavailable" in result.stderr
