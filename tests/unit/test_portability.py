import json
import shutil
from contextlib import closing
from zipfile import ZipFile

import pytest
from filelock import FileLock, Timeout

from autoresearch.models.blackboard import BlackboardCard, WantItem
from autoresearch.models.tree import BranchNode
from autoresearch.storage.blackboard_fs import save_card, save_want, search_cards
from autoresearch.storage.blobs import put_blob
from autoresearch.storage.capsule import (
    create_capsule,
    insert_branch,
    open_capsule,
    pack_capsule,
    portable_text,
    resolve_uri,
    to_uri,
    unpack_capsule,
)
from autoresearch.storage.db import connect, emit, state, transaction
from autoresearch.storage.references import scan_references, search_references


def test_copy_with_source_removed(tmp_path, manifest):
    a = tmp_path / "tmp_dir_A"
    root = create_capsule(a / "移动 topic.arproj", manifest)
    branch = BranchNode(
        id="B-001",
        title="Scale",
        epistemic_move="TOY_PROBE",
        niche_tag="scaling",
        hypothesis="homogeneity",
    )
    with closing(connect(root)) as db:
        with transaction(db):
            insert_branch(root, db, branch)
            ref = root / "references" / "article.tex"
            ref.write_text("A compact passage on homogeneity.", encoding="utf8")
            scan_references(root, db)
            blob = put_blob(root, db, "values.npz", b"values", branch.id)
            script = root / "branches/B-001/scripts/check.py"
            script.write_text("assert True", encoding="utf8")
            card = BlackboardCard(
                id="L1-001",
                tier="L1",
                card_type="law",
                title="Bound",
                statement="uniform modulus",
                source_branch_id=branch.id,
                provenance_backend="codex_cli",
                provenance_model="pinned-1",
                repro_script_uri=to_uri(root, script),
                artifact_blob_uris=[blob["blob_uri"]],
            )
            save_card(root, db, card)
            want = WantItem(
                id="WANT-001", requester_branch_id=branch.id, title="Goal", formal_gap="bound"
            )
            save_want(root, db, want)
            db.execute("UPDATE run_state SET iteration=17, status='PAUSED'")
            emit(db, "TEST", {"card": card.file_uri}, branch.id)
        before = state(db)
        archive = pack_capsule(root, tmp_path / "portable.zip")
    with ZipFile(archive) as bundle:
        assert not any(p.endswith(("-wal", "-shm", ".lock")) for p in bundle.namelist())
        for path in bundle.namelist():
            data = bundle.read(path)
            for name in (str(a), a.as_posix(), json.dumps(str(a))[1:-1]):
                assert name.encode() not in data
    shutil.rmtree(a)
    assert not a.exists()
    other = unpack_capsule(archive, tmp_path / "tmp_dir_B" / "different location")
    assert open_capsule(other) == manifest
    with closing(connect(other)) as db:
        assert state(db) == before
        assert (
            search_references(db, "homogeneity")[0]["file_uri"]
            == "capsule://references/article.tex"
        )
        assert search_cards(db, "modulus")[0]["id"] == card.id
        for uri in (
            branch.workspace_uri,
            card.file_uri,
            card.repro_script_uri,
            blob["blob_uri"],
            want.file_uri,
            "capsule://references/article.tex",
        ):
            assert resolve_uri(other, uri).exists()
        assert resolve_uri(other, blob["blob_uri"]).read_bytes() == b"values"
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT count(*) FROM branches").fetchone()[0] == 1
        assert db.execute("SELECT payload_json FROM events WHERE event_type='TEST'").fetchone()


def test_hostile_archive(tmp_path):
    with ZipFile(tmp_path / "bad.zip", "w") as bundle:
        bundle.writestr("a.arproj/../../outside", "anything")
    with pytest.raises(ValueError):
        unpack_capsule(tmp_path / "bad.zip", tmp_path)
    assert not (tmp_path / "outside").exists()


def test_busy_capsule_and_corrupted_blob(capsule, tmp_path):
    with FileLock(capsule / ".lock"), pytest.raises(Timeout):
        pack_capsule(capsule, tmp_path / "busy.zip")
    with closing(connect(capsule)) as db:
        blob = put_blob(capsule, db, "x.npz", b"original")
    resolve_uri(capsule, blob["blob_uri"]).write_bytes(b"broken")
    with pytest.raises(ValueError, match="corrupt blob"):
        pack_capsule(capsule, tmp_path / "bad.zip")


def test_diagnostics_do_not_leak_local_paths(capsule):
    path = capsule / "branches" / "B-001" / "scripts" / "p.py"
    message = f'File "{path}", line 1\nFile "/home/worker/runtime.py"\nhttps://example.org'
    assert portable_text(message, capsule) == (
        'File "capsule://branches/B-001/scripts/p.py", line 1\nFile "<local-path>"\nhttps://example.org'
    )
