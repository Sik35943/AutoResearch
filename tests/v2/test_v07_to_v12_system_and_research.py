"""Deterministic V2 tests for invariants V07 through V12."""

from contextlib import closing

import pytest

from autoresearch.engine.acceptance import (
    bind_claim_to_acceptance,
    evaluate_acceptance,
    register_acceptance_item,
)
from autoresearch.engine.delivery import enqueue_inbox, latency_metrics
from autoresearch.engine.evidence import (
    open_challenge,
    record_eval_access,
    register_claim,
    register_eval_dataset,
)
from autoresearch.engine.resources import (
    FairDirectionScheduler,
    MachineLedger,
    accounting_boundary,
)
from autoresearch.engine.scopes import create_scope, ensure_global_scope
from autoresearch.engine.search_jobs import dispose_cross_direction_match, match_cross_direction
from autoresearch.models.tree import BranchNode
from autoresearch.storage.capsule import insert_branch
from autoresearch.storage.db import connect, emit, transaction


def test_v07_machine_ledger_uncertain_ticket_survives_restart(tmp_path):
    ledger_path = tmp_path / "machine" / "machine_ledger.sqlite"
    ledger = MachineLedger(ledger_path)
    # Project A reserves the last slot (cap=1.0) and enters UNCERTAIN state.
    ledger.reserve("op-proj-a-1", "proj_a", "research", 1.0, cap=1.0, unit="call_slot")
    ledger.mark_uncertain("op-proj-a-1")

    # Simulate service restart opening a fresh MachineLedger instance for Project B.
    restarted = MachineLedger(ledger_path)
    recovered = restarted.recover_all()
    assert recovered["uncertain_count"] == 1
    assert recovered["held_by_unit"]["call_slot"] == 1.0

    with pytest.raises(ValueError, match="Machine hard cap exceeded"):
        restarted.reserve("op-proj-b-1", "proj_b", "research", 1.0, cap=1.0, unit="call_slot")

    # Explicit boundary notice when machine_hard_cap is disabled vs enabled.
    assert accounting_boundary(False)["boundary"] == "project_only"
    assert accounting_boundary(True)["boundary"] == "machine_hard_cap"


def test_v08_fair_direction_scheduler_resists_fork_spam(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        ensure_global_scope(db)
        create_scope(db, "S-GLOBAL", scope_id="S-A", weight=1.0, max_depth=2)
        create_scope(db, "S-GLOBAL", scope_id="S-B", weight=1.0, max_depth=2)
        for i in range(100):
            db.execute(
                """INSERT INTO tasks(task_id, owner_scope_id, status, priority, created_at, updated_at)
                   VALUES(?, 'S-A', 'READY', 0.9, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
                (f"T-A-{i:03d}",),
            )
        db.execute(
            """INSERT INTO tasks(task_id, owner_scope_id, status, priority, created_at, updated_at)
               VALUES('T-B-long', 'S-B', 'READY', 0.1, '2026-01-01T00:00:01Z', '2026-01-01T00:00:01Z')"""
        )

        sched = FairDirectionScheduler()
        picks = []
        for _ in range(4):
            t = sched.select_next_task(db)
            picks.append(t["owner_scope_id"])
            db.execute("UPDATE tasks SET status='CLOSED' WHERE task_id=?", (t["task_id"],))
        # Equal weights -> B MUST get scheduled fairly despite A having 100 tasks!
        assert picks.count("S-B") == 1 or picks[:2] == ["S-A", "S-B"]
        assert "S-B" in picks[:2]


def test_v09_immediate_guard_and_honest_t0_missing_rate(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        ensure_global_scope(db)
        register_claim(db, "P1", None, "Important premise", validity_status="VALID")
        # Open critical challenge while planning slot is busy (not handled yet).
        chg = open_challenge(db, "P1", 1, "probe-1", "global", severity="CRITICAL")
        assert chg["guard_applied_at"] is not None
        # Add an inbox item without T0 to verify T0 is never fabricated as T1.
        seq = emit(db, "FINDING_REPORTED", {"x": 1})
        enqueue_inbox(db, "S-GLOBAL", seq, "FINDING_REPORTED", "NORMAL", {"x": 1}, t0_ready_at=None)

        lat = latency_metrics(db)
        assert lat["t1_to_guard"]["count"] == 1
        assert lat["t0_missing_count"] == lat["total_inbox_items"]
        assert lat["t0_missing_rate"] == 1.0
        assert lat["t0_to_t1"]["count"] == 0


def test_v10_renamed_eval_dataset_contamination_across_lineage(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        insert_branch(
            capsule,
            db,
            BranchNode(id="B-001", title="A", epistemic_move="TOY_PROBE", niche_tag="a", hypothesis="h"),
        )
        insert_branch(
            capsule,
            db,
            BranchNode(
                id="B-002",
                parent_id="B-001",
                title="B",
                epistemic_move="DEEP_DERIVATION",
                niche_tag="b",
                hypothesis="h2",
            ),
        )
        register_eval_dataset(db, "ds_v1", "fp-shared-999", "BLIND_FINAL", aliases=["eval_orig.csv"])
        register_eval_dataset(db, "ds_renamed", "fp-shared-999", "BLIND_FINAL", aliases=["eval_copy.csv"])

        first = record_eval_access(db, "ds_v1", "B-001", "FEEDBACK", candidate_ref="cand-1")
        assert first["independence_verified"] == 1

        second = record_eval_access(db, "ds_renamed", "B-002", "BLIND_VERDICT", candidate_ref="cand-2")
        assert second["independence_verified"] == 0
        assert len(second["contaminated_by"]) == 1
        assert second["contaminated_by"][0]["dataset_id"] == "ds_v1"


def test_v11_cross_direction_matching_cap_and_no_hard_waits(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        ensure_global_scope(db)
        create_scope(db, "S-GLOBAL", scope_id="S-A", mandate={"title": "A", "hypothesis": "peak depth"}, max_depth=2)
        create_scope(db, "S-GLOBAL", scope_id="S-B", mandate={"title": "B", "hypothesis": "peak depth inversion"}, max_depth=2)

        for i in range(4):
            seq = emit(db, "FINDING_REPORTED", {"i": i})
            match_cross_direction(
                db,
                source_event_id=seq,
                source_scope_id="S-A",
                source_evidence_ref=f"F-{i}",
                trigger_kind="indistinguishable_explanations",
                public_problem_card={
                    "subject": "peak depth",
                    "observable": "peak intensity",
                    "conditions": "known center",
                },
                max_per_version=2,
            )

        hints = db.execute("SELECT * FROM cross_direction_matches WHERE target_scope_id='S-B'").fetchall()
        assert len(hints) == 2
        # Never creates hard execution waits.
        assert db.execute("SELECT count(*) FROM execution_dependencies").fetchone()[0] == 0

        # Anti-loop: reverse recommendation with same ref is skipped.
        seq_rev = emit(db, "FINDING_REPORTED", {"rev": True})
        rev = match_cross_direction(
            db,
            source_event_id=seq_rev,
            source_scope_id="S-B",
            source_evidence_ref="F-0",
            trigger_kind="reusable_method",
            public_problem_card={"subject": "peak depth"},
        )
        assert rev == []

        disposed = dispose_cross_direction_match(db, hints[0]["match_id"], "IGNORED", "out of scope")
        assert disposed["status"] == "IGNORED"
        assert disposed["disposition_reason"] == "out of scope"


def test_v12_acceptance_namespace_isolation(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        register_acceptance_item(db, "G2", "Two-height width <= 0.5m", task_namespace="main")
        register_acceptance_item(db, "O1", "Open lateral selection", task_namespace="open_O1")
        register_claim(db, "CLM-O1", None, "Lateral x=3m separates H1/H2", task_namespace="open_O1", validity_status="VALID")
        register_claim(db, "CLM-G2", None, "Delta=2 gives width 100/207", task_namespace="main", validity_status="VALID")

        with pytest.raises(ValueError, match="Namespace mismatch"):
            bind_claim_to_acceptance(db, "G2", "CLM-O1", 1)

        bind_claim_to_acceptance(db, "G2", "CLM-G2", 1)
        bind_claim_to_acceptance(db, "O1", "CLM-O1", 1)
        acc = evaluate_acceptance(db)
        assert acc["all_satisfied"] is True
        assert {i["item_id"]: i["status"] for i in acc["items"]} == {
            "G2": "SATISFIED",
            "O1": "SATISFIED",
        }
