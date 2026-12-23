"""Deterministic V2 fault-injection tests for invariants V01 through V06."""

from contextlib import closing
from itertools import permutations

import pytest

from autoresearch.engine.delivery import (
    accept_report,
    ack_inbox,
    commit_action,
    enqueue_inbox,
    read_inbox,
)
from autoresearch.engine.evidence import (
    assemble_context,
    check_claim_usable,
    invalidate_calibration,
    open_challenge,
    record_context_citations,
    register_claim,
    resolve_challenge,
    retract_premise,
)
from autoresearch.engine.guardrails import checkpoint, get_checkpoint
from autoresearch.engine.scopes import create_scope, ensure_global_scope, handoff_scope
from autoresearch.models.tree import BranchNode
from autoresearch.models.v2 import ResearchResultBody, SubmissionEnvelope
from autoresearch.storage.capsule import insert_branch
from autoresearch.storage.db import connect, emit, transaction


def _seed_scope_and_branch(capsule, db, bid="B-001", scope_id="S-A"):
    ensure_global_scope(db)
    create_scope(db, "S-GLOBAL", root_branch_id=bid, scope_id=scope_id, max_depth=2)
    insert_branch(
        capsule,
        db,
        BranchNode(
            id=bid,
            title=bid,
            epistemic_move="TOY_PROBE",
            niche_tag="n1",
            hypothesis="Test",
        ),
    )
    db.execute(
        """INSERT INTO tasks(task_id, branch_id, owner_scope_id, created_at, updated_at)
           VALUES(?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
        (f"T-{bid}", bid, scope_id),
    )
    db.execute(
        """INSERT INTO attempts(attempt_id, task_id, experiment_id, replicate_id, lease_epoch, started_at)
           VALUES(?, ?, ?, 'rep-1', 1, '2026-01-01T00:00:00Z')""",
        (f"ATT-{bid}", f"T-{bid}", f"EXP-{bid}"),
    )


def test_v01_early_final_redelivery_and_conflict_isolation(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        _seed_scope_and_branch(capsule, db)
        body = ResearchResultBody(
            task_outcome="refuted",
            question="Unique depth from single peak",
            observed=["peak 5 matches (2,10) and (4,20)"],
            candidate_claims=["nonunique@1"],
        )
        early = SubmissionEnvelope(
            attempt_id="ATT-B-001",
            submission_id="SUB-early",
            stage="early",
            finding_id="F17",
            revision=1,
            body=body,
            lease_epoch=1,
            evidence_bundle_hash="hash-1",
            replicate_id="rep-1",
            scope_id="S-A",
            task_id="T-B-001",
            branch_id="B-001",
        )
        final = early.model_copy(update={"submission_id": "SUB-final", "stage": "final"})

        r1 = accept_report(capsule, db, early)
        r2 = accept_report(capsule, db, early)  # exact redelivery
        r3 = accept_report(capsule, db, final)
        r4 = accept_report(capsule, db, final)  # exact redelivery

        assert not r1["deduplicated"] and r2["deduplicated"]
        assert not r3["deduplicated"] and r4["deduplicated"]
        assert db.execute("SELECT count(*) FROM verification_jobs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM findings WHERE finding_id='F17'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM submissions WHERE conflict_flag=0").fetchone()[0] == 2

        # Same submission_id with DIFFERENT content -> conflict isolated, no second action.
        tampered = early.model_copy(
            update={"body": body.model_copy(update={"observed": ["tampered"]})}
        )
        r5 = accept_report(capsule, db, tampered)
        assert r5["conflict"] is True
        assert db.execute("SELECT count(*) FROM verification_jobs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM submissions WHERE conflict_flag=1").fetchone()[0] == 1


def test_v02_five_distinct_replicates_with_redeliveries(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        _seed_scope_and_branch(capsule, db)
        receipts = []
        for i in range(1, 6):
            att_id = f"ATT-R{i}"
            db.execute(
                """INSERT INTO attempts(attempt_id, task_id, experiment_id, replicate_id, lease_epoch, started_at)
                   VALUES(?, 'T-B-001', 'EXP-SEED', ?, 1, '2026-01-01T00:00:00Z')""",
                (att_id, f"seed-{i}"),
            )
            body = ResearchResultBody(
                task_outcome="supported",
                question="Seeded replicate",
                observed=[f"seed-{i} ok"],
                candidate_claims=[f"claim-seed-{i}@1"],
            )
            for stage in ("early", "final"):
                env = SubmissionEnvelope(
                    attempt_id=att_id,
                    submission_id=f"SUB-{i}-{stage}",
                    stage=stage,
                    finding_id=f"F-R{i}",
                    revision=1,
                    body=body,
                    lease_epoch=1,
                    replicate_id=f"seed-{i}",
                    scope_id="S-A",
                    task_id="T-B-001",
                    branch_id="B-001",
                )
                receipts.append(accept_report(capsule, db, env))
                receipts.append(accept_report(capsule, db, env))

        assert len(receipts) == 20
        assert db.execute("SELECT count(*) FROM submissions").fetchone()[0] == 10
        assert db.execute("SELECT count(*) FROM verification_jobs").fetchone()[0] == 5


def test_v03_handoff_preserves_read_and_fences_stale_epoch(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        ensure_global_scope(db)
        create_scope(db, "S-GLOBAL", scope_id="S-A", max_depth=2)
        e41 = emit(db, "FINDING_REPORTED", {"id": 41})
        enqueue_inbox(db, "S-A", e41, "FINDING_REPORTED", "HIGH", {"id": 41})

        # Old lead (epoch 1) reads E41 (PENDING -> READ, NOT handled).
        read = read_inbox(db, "S-A", owner_epoch=1)
        assert [r["event_id"] for r in read] == [e41]
        assert read[0]["status"] == "READ"

        # Handoff to epoch 2 while E42 arrives concurrently.
        handoff = handoff_scope(db, "S-A", "lead-v2", "rotation")
        assert handoff["from_epoch"] == 1 and handoff["to_epoch"] == 2
        assert e41 in handoff["transferred_event_ids"]

        e42 = emit(db, "FINDING_REPORTED", {"id": 42})
        enqueue_inbox(db, "S-A", e42, "FINDING_REPORTED", "HIGH", {"id": 42})

        # Stale epoch 1 ack and command MUST be rejected.
        with pytest.raises(PermissionError):
            ack_inbox(db, "S-A", owner_epoch=1, event_ids=[e41], decision_id="DEC-stale")
        stale = commit_action(
            capsule,
            db,
            {
                "scope_id": "S-A",
                "owner_epoch": 1,
                "action_key": "stale-cmd-1",
                "decision_kind": "dispatch_task",
                "read_event_ids": [e41],
            },
        )
        assert stale["status"] == "REJECTED_STALE"

        # New epoch 2 sees BOTH read-unhandled E41 and new E42 and can dispose them.
        new_items = read_inbox(db, "S-A", owner_epoch=2)
        assert {r["event_id"] for r in new_items} == {e41, e42}
        ok = commit_action(
            capsule,
            db,
            {
                "scope_id": "S-A",
                "owner_epoch": 2,
                "action_key": "new-cmd-2",
                "decision_kind": "no_action",
                "read_event_ids": [e41, e42],
            },
        )
        assert ok["status"] == "COMMITTED"
        assert (
            db.execute(
                "SELECT count(*) FROM inbox_items WHERE scope_id='S-A' AND status!='HANDLED'"
            ).fetchone()[0]
            == 0
        )


def test_v04_two_concurrent_challenges_all_six_orders(capsule):
    traces = [
        t
        for t in permutations(("Q1", "Q2", "R1", "R2"))
        if all(t.index("Q" + i) < t.index("R" + i) for i in "12")
    ]
    assert len(traces) == 6
    for idx, trace in enumerate(traces):
        cid = f"CLM-{idx}"
        with closing(connect(capsule)) as db, transaction(db):
            ensure_global_scope(db)
            register_claim(db, cid, None, "Claim under dual challenge", revision=1, validity_status="VALID")
            open_ids = {}
            for step in trace:
                if step.startswith("Q"):
                    chg = open_challenge(db, cid, 1, f"ref-{step}", "scope", severity="CRITICAL")
                    open_ids[step[1]] = chg["challenge_id"]
                    assert chg["guard_applied_at"] is not None
                else:
                    res = resolve_challenge(
                        db, open_ids.pop(step[1]), "RESOLVED_DISMISSED", f"ver-{step}"
                    )
                    usable, _ = check_claim_usable(db, cid, 1)
                    if open_ids:
                        assert not usable and not res["usable"]
                    else:
                        assert usable and res["usable"]


def test_v05_disjunctive_support_and_shared_calibration(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        ensure_global_scope(db)
        register_claim(db, "A", None, "Obs A", validity_status="VALID")
        register_claim(db, "B", None, "Obs B", validity_status="VALID")
        register_claim(db, "C", None, "Obs C", validity_status="VALID")
        register_claim(
            db,
            "H",
            None,
            "H = (A AND B) OR C",
            validity_status="VALID",
            supports=[
                {"support_id": "SUP-AB", "premise_refs": ["A@1", "B@1"], "shared_calibration_refs": ["CAL-D"]},
                {"support_id": "SUP-C", "premise_refs": ["C@1"], "shared_calibration_refs": ["CAL-D"]},
            ],
        )
        # Retract A -> SUP-AB dies, SUP-C survives -> H stays usable!
        res_a = retract_premise(db, "A@1", "sensor drift")
        assert any(p["claim_id"] == "H" for p in res_a["preserved_claims"])
        assert check_claim_usable(db, "H", 1)[0] is True

        # Now invalidate shared calibration D -> BOTH paths fail -> H becomes contested/unusable!
        res_d = invalidate_calibration(db, "CAL-D", "bad calibration")
        assert any(a["claim_id"] == "H" for a in res_d["affected_claims"])
        assert check_claim_usable(db, "H", 1)[0] is False


def test_v06_retraction_revokes_used_as_basis_session_only(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        _seed_scope_and_branch(capsule, db, bid="B-001", scope_id="S-B")
        insert_branch(
            capsule,
            db,
            BranchNode(id="B-002", title="C", epistemic_move="TOY_PROBE", niche_tag="n2", hypothesis="Independent"),
        )
        register_claim(db, "H", None, "Claim H", validity_status="VALID")
        checkpoint(db, "native_session:B-001", {"id": "11111111-1111-1111-1111-111111111111", "binding": "abc"})
        checkpoint(db, "last_report:B-001", {"uri": "capsule://branches/B-001/research/00000001/report.md", "sha256": "deadbeef"})
        checkpoint(db, "native_session:B-002", {"id": "22222222-2222-2222-2222-222222222222", "binding": "def"})

        record_context_citations(db, "ctx-B", [{"evidence_ref": "H@1", "use_kind": "USED_AS_BASIS"}], branch_id="B-001", scope_id="S-B")
        record_context_citations(db, "ctx-C", [{"evidence_ref": "H@1", "use_kind": "HISTORICAL_CHALLENGE"}], branch_id="B-002", scope_id="S-GLOBAL")

        res = retract_premise(db, "H@1", "counterexample")
        assert res["taint"]["revoked_branches"] == ["B-001"]
        assert get_checkpoint(db, "native_session:B-001") is None
        assert get_checkpoint(db, "revoked_sessions:B-001")
        assert get_checkpoint(db, "last_report:B-001")["tainted"] is True
        # Independent branch B-002 untouched!
        assert get_checkpoint(db, "native_session:B-002") is not None

        rebuilt = assemble_context(db, capsule, {"id": "B-001"}, "S-B")
        assert rebuilt["tainted_session_revoked"] is True
        assert rebuilt["rebuilt_clean_context"] is True
        assert any(n["claim_id"] == "H" for n in rebuilt["retracted_notices"])
