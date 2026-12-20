"""Storage-level assertions. Sandbox/critic calls are exercised by engine tests."""

import hashlib
from contextlib import closing

import pytest

from autoresearch.models.blackboard import BlackboardCard, DependencyEdge, WantItem
from autoresearch.models.tree import BranchNode
from autoresearch.storage.blackboard_fs import (
    promote_card,
    save_card,
    save_want,
    search_cards,
    sync_board,
)
from autoresearch.storage.capsule import insert_branch, resolve_uri, to_uri
from autoresearch.storage.db import connect, transaction


@pytest.fixture
def board(capsule):
    branch = BranchNode(
        id="B-001",
        title="One",
        epistemic_move="TOY_PROBE",
        niche_tag="probe",
        hypothesis="Test bounds",
    )
    with closing(connect(capsule)) as db:
        with transaction(db):
            insert_branch(capsule, db, branch)
        yield db


def card(card_id, **kwargs):
    return BlackboardCard(
        id=card_id,
        tier=card_id.split("-")[0],
        card_type="lemma",
        title=card_id,
        statement="Smallest bound",
        source_branch_id="B-001",
        provenance_backend="codex_cli",
        provenance_model="pinned-1",
        **kwargs,
    )


def test_cycle_rolls_back_edges_and_files(capsule, board):
    a, b, c = [card(f"L1-00{i}") for i in range(1, 4)]
    with transaction(board):
        save_card(capsule, board, a)
        save_card(capsule, board, b, [DependencyEdge(card_id=b.id, depends_on_id=a.id)])
        save_card(capsule, board, c, [DependencyEdge(card_id=c.id, depends_on_id=b.id)])
    path = resolve_uri(capsule, a.file_uri)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="cycle"), transaction(board):
        a.statement = "Uncommitted"
        save_card(capsule, board, a, [DependencyEdge(card_id=a.id, depends_on_id=c.id)])
    assert path.read_bytes() == before
    assert not search_cards(board, "uncommitted")
    assert board.execute("SELECT count(*) FROM card_dependencies").fetchone()[0] == 2
    assert len(search_cards(board, 'bound "* )', top_k=2)) == 2


def test_want_edits_and_rebuild(capsule, board):
    want = WantItem(
        id="WANT-001", requester_branch_id="B-001", title="Gap", formal_gap="Which sign?"
    )
    with transaction(board):
        save_want(capsule, board, want)
        save_card(capsule, board, card("L1-001"))
    path = resolve_uri(capsule, want.file_uri)
    path.write_bytes(path.read_bytes().replace(b"Which sign?", b"How large?"))
    with transaction(board):
        sync_board(capsule, board)
    assert board.execute("SELECT formal_gap FROM want_items").fetchone()[0] == "How large?"
    path.unlink()
    with transaction(board):
        sync_board(capsule, board)
    assert b"How large?" in path.read_bytes()
    want.status, want.satisfied_by_card_id = "SATISFIED", "L1-001"
    with pytest.raises(ValueError), transaction(board):
        save_want(capsule, board, want)


def test_gate_checks_script_and_critic_and_restores_committed_markdown(capsule, board):
    source = capsule / "branches/B-001/scripts/proof.py"
    source.write_bytes(b"assert 1 == 1\n")
    sandbox = {"script_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "exit_code": 0}
    critic = {"verdict": "PROMOTE_L2", "model": "pinned-1", "fresh_context": True}
    verified = card(
        "L2-001",
        verification_status="CRITIC_APPROVED",
        repro_script_uri=to_uri(capsule, source),
        verification_evidence={"sandbox": sandbox, "critic": critic},
    )
    path = resolve_uri(capsule, verified.file_uri)
    with pytest.raises(ValueError), transaction(board):
        save_card(capsule, board, verified)
    for section, key, invalid in [
        ("sandbox", "exit_code", 1),
        ("sandbox", "script_sha256", "0" * 64),
        ("critic", "fresh_context", False),
        ("critic", "verdict", "DOWNGRADE_L1"),
    ]:
        bad = verified.model_copy(deep=True)
        bad.verification_evidence[section][key] = invalid
        with pytest.raises(ValueError), transaction(board):
            promote_card(capsule, board, bad)
        assert not path.exists() and not search_cards(board, "bound")
    with transaction(board):
        promote_card(capsule, board, verified)
    original = path.read_bytes()
    path.write_bytes(original.replace(b"Smallest", b"Largest"))
    with transaction(board):
        sync_board(capsule, board)
    assert path.read_bytes() == original
    assert not search_cards(board, "Largest")
    path.with_name("L2-002.md").write_bytes(original.replace(b"L2-001", b"L2-002"))
    with pytest.raises(ValueError), transaction(board):
        sync_board(capsule, board)
    assert len(search_cards(board, "bound")) == 1
