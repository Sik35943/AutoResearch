import hashlib
from contextlib import closing

import pytest

from autoresearch.engine.scheduler import (
    director_digest,
    match_wants,
    relevant_cards,
    select_branch,
)
from autoresearch.models.blackboard import BlackboardCard, DependencyEdge, WantItem
from autoresearch.models.tree import BranchNode
from autoresearch.storage.blackboard_fs import promote_card, save_card, save_want
from autoresearch.storage.capsule import insert_branch, to_uri
from autoresearch.storage.db import connect, transaction


@pytest.fixture
def db(capsule):
    with closing(connect(capsule)) as conn:
        with transaction(conn):
            for index, tag in enumerate(("one", "one", "two"), 1):
                insert_branch(
                    capsule,
                    conn,
                    BranchNode(
                        id=f"B-{index:03}",
                        title="Relevant",
                        hypothesis="Hypothesis",
                        epistemic_move="REFORMULATION",
                        niche_tag=tag,
                    ),
                )
        yield conn


def test_elites_account_for_closed_history_and_prior(db):
    assert select_branch(db)["id"] == "B-001"
    db.execute("UPDATE branches SET priority_score=2 WHERE id='B-002'")
    assert select_branch(db)["id"] == "B-002"
    db.execute("UPDATE branches SET status='SOLVED', ucb_visits=100 WHERE id='B-001'")
    assert select_branch(db)["id"] == "B-003"
    db.execute("UPDATE branches SET status='HIBERNATED'")
    assert select_branch(db) is None


def test_extreme_priority_cannot_starve_another_niche(db):
    db.execute("UPDATE branches SET priority_score=1e20, ucb_value=1 WHERE niche_tag='one'")
    for _ in range(50):
        chosen = select_branch(db)
        db.execute("UPDATE branches SET ucb_visits=ucb_visits+1 WHERE id=?", (chosen["id"],))
    assert min(row[0] for row in db.execute("SELECT ucb_visits FROM branches")) > 0


def _card(card_id, statement, **fields):
    return BlackboardCard(
        id=card_id,
        tier=card_id.split("-")[0],
        card_type="lemma",
        title="Asset",
        statement=statement,
        source_branch_id="B-002",
        provenance_backend="codex_cli",
        provenance_model="pinned-1",
        **fields,
    )


def test_context_deduplicates_dependencies_and_removes_logs(db, capsule):
    with transaction(db):
        for n, text in enumerate(("First", "Second", "Third", "Relevant", "Unrelated"), 1):
            card = _card(f"L1-{n:03}", text)
            deps = (
                [DependencyEdge(card_id=card.id, depends_on_id=f"L1-{n - 1:03}")]
                if 1 < n < 4
                else []
            )
            save_card(capsule, db, card, deps)
        db.execute("INSERT INTO branch_cards VALUES('B-001','L1-003')")
    cards = relevant_cards(db, select_branch(db), top_k=1)
    assert [card["id"] for card in cards] == [f"L1-{n:03}" for n in range(1, 5)]
    assert all("verification_evidence" not in card for card in cards)
    digest = director_digest(db)
    assert not digest["cards"] and len(digest["branches"]) == 3


def test_want_matches_only_new_verified_exact_terms(db, capsule):
    with transaction(db):
        for n, (gap, keys) in enumerate(
            [
                ("A missing statement", ["UNIFORM", "bound"]),
                ("Uniform upper bound", []),
                ("A different problem", ["Bounded"]),
                ("A different problem", ["nonuniform", "upper"]),
                ("Uniform upper bound", []),
            ],
            1,
        ):
            save_want(
                capsule,
                db,
                WantItem(
                    id=f"WANT-{n:03}",
                    requester_branch_id="B-001",
                    formal_gap=gap,
                    keywords=keys,
                    title="Gap",
                    status="CLOSED" if n == 5 else "OPEN",
                    created_at="2026-01-02T00:00:00Z",
                ),
            )
        save_card(capsule, db, _card("L1-001", "Uniform upper bound"))
    assert not match_wants(db)
    source = capsule / "branches/B-002/scripts/test.py"
    source.write_bytes(b"assert 1 <= 2")
    verified = _card(
        "L2-001",
        "A uniform upper bound.",
        repro_script_uri=to_uri(capsule, source),
        verification_status="CRITIC_APPROVED",
        created_at="2026-01-01T00:00:00Z",
        verification_evidence={
            "sandbox": {
                "exit_code": 0,
                "script_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            },
            "critic": {"verdict": "PROMOTE_L2", "model": "pinned-1", "fresh_context": True},
        },
    )
    with transaction(db):
        promote_card(capsule, db, verified)
    assert not match_wants(db)
    current = verified.model_copy(
        update={
            "id": "L2-002",
            "file_uri": "capsule://blackboard/L2/L2-002.md",
            "created_at": "2026-01-03T00:00:00Z",
        }
    )
    with transaction(db):
        promote_card(capsule, db, current)
    db.execute("PRAGMA query_only=ON")
    assert [(w.id, c.id) for w, c in match_wants(db)] == [
        ("WANT-001", "L2-002"),
        ("WANT-002", "L2-002"),
    ]
    digest = director_digest(db)
    assert len(digest["wants"]) == 4 and len(digest["cards"]) == 2
