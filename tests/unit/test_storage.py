import sqlite3
from contextlib import closing

import pytest
from autoresearch.storage.blackboard_fs import save_card, search_cards, sync_board
from pydantic import ValidationError

from autoresearch.models.blackboard import BlackboardCard
from autoresearch.models.manifest import ModelPolicy
from autoresearch.storage import db
from autoresearch.storage.capsule import open_capsule, resolve_uri


def test_schema_and_atomicity(capsule, manifest):
    assert open_capsule(capsule) == manifest
    path = capsule / "blackboard/L1/L1-001.md"
    card = BlackboardCard(
        id="L1-001",
        tier="L1",
        card_type="law",
        title="Guess",
        statement="Origin",
        provenance_backend="codex_cli",
        provenance_model="pinned-1",
    )
    with closing(db.connect(capsule)) as conn:
        assert [
            conn.execute("PRAGMA " + key).fetchone()[0]
            for key in ("journal_mode", "foreign_keys", "synchronous")
        ] == ["wal", 1, 1]
        with pytest.raises(sqlite3.IntegrityError), db.transaction(conn):
            save_card(capsule, conn, card)
            db.emit(conn, "ABORT")
            conn.execute("UPDATE run_state SET status='UNKNOWN'")
        assert db.state(conn)["status"] == "IDLE"
        assert not path.exists() and not search_cards(conn, "Origin")
        assert not conn.execute("SELECT seq FROM events WHERE event_type='ABORT'").fetchone()
        with db.transaction(conn):
            save_card(capsule, conn, card)
        path.write_text(
            path.read_text(encoding="utf8").replace("Origin", "Revised"), encoding="utf8"
        )
        with db.transaction(conn):
            sync_board(capsule, conn)
        assert search_cards(conn, "Revised")[0]["statement"] == "Revised"
        assert not search_cards(conn, "Origin")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM events")


def test_projection_crash(capsule, monkeypatch):
    path = capsule / "branches/B-001/notes.md"

    def fail(*args):
        raise OSError("simulated interruption")

    with closing(db.connect(capsule)) as conn, monkeypatch.context() as patch:
        patch.setattr(db, "atomic_write", fail)
        with pytest.raises(OSError), db.transaction(conn):
            db.stage_write(conn, path, b"recover")
            conn.execute("UPDATE run_state SET iteration=1")
        assert not path.exists()
    with closing(db.connect(capsule)) as conn:
        assert path.read_bytes() == b"recover" and db.state(conn)["iteration"] == 1
        assert not conn.execute("SELECT * FROM pending_files").fetchall()


@pytest.mark.parametrize(
    "uri",
    [
        "D:/test",
        "capsule:///etc/x",
        "capsule://a/../b",
        "capsule://a\\..\\b",
        "capsule://%2e%2e/secret",
        "capsule://aux.txt",
        "capsule://x:ads",
    ],
)
def test_boundaries(capsule, uri):
    with pytest.raises(ValueError):
        resolve_uri(capsule, uri)


def test_immutable_policy(manifest):
    for field in ("strict_pin", "halt_on_error"):
        with pytest.raises(ValidationError):
            ModelPolicy(default=manifest.model_policy.default, **{field: False})
    with pytest.raises(ValidationError):
        BlackboardCard(
            id="L2-001",
            tier="L2",
            card_type="lemma",
            title="bad",
            statement="bad",
            provenance_backend="codex_cli",
            provenance_model="test",
        )
