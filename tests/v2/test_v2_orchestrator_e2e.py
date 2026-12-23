"""End-to-end V2 orchestrator, dependencies, search jobs, manuscript guards, migration, and REST API tests."""

import asyncio
import json
import sqlite3
from contextlib import closing
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from autoresearch.backends.mock import MockBackend
from autoresearch.config import MachineConfig, register_project
from autoresearch.engine.dependencies import (
    add_dependency,
    evaluate_task_dependencies,
    notify_target_resolved,
)
from autoresearch.engine.evidence import open_challenge, register_claim
from autoresearch.engine.manuscript import write_manuscript
from autoresearch.engine.prompts import Context
from autoresearch.engine.runner import Runner
from autoresearch.engine.scopes import ensure_global_scope
from autoresearch.engine.search_jobs import (
    cancel_search_subscription,
    execute_search_job,
    request_search,
)
from autoresearch.models.blackboard import BlackboardCard
from autoresearch.models.manifest import Manifest
from autoresearch.models.v2 import SearchJobSpec
from autoresearch.server.app import create_app
from autoresearch.storage.blackboard_fs import promote_card
from autoresearch.storage.capsule import create_capsule, load_manifest, manifest_bytes
from autoresearch.storage.db import connect, decode_row, transaction
from autoresearch.storage.migrations import backup_and_upgrade_capsule


def _v2_manifest(mode="v2_hierarchical"):
    return Manifest(
        name="V2Test",
        problem={"title": "Depth Inversion", "statement": "Test V2", "success_criteria": ["G1 exact"]},
        model_policy={"default": {"backend": "codex_cli", "model": "pinned-1", "reasoning_effort": "medium"}},
        execution={"enabled_tools": {"exa_search": False, "latex_compile": False}, "architecture": {"mode": mode}},
    )


async def test_plan_b_a2_dead_end_handled_while_b_still_running(tmp_path):
    root = create_capsule(tmp_path / "planb.arproj", _v2_manifest("v2_hierarchical"))
    b_started = asyncio.Event()
    b_release = asyncio.Event()
    a_lead_called = asyncio.Event()
    calls = []

    async def respond(spec, req):
        data = json.loads(req.prompt)
        calls.append((req.role, req.branch_id, data.get("step")))
        if req.role == "director" and data.get("step") == "AXIOM_INIT":
            return {
                "initial_axioms": [],
                "known_barriers": [],
                "hidden_assumptions": [],
                "branches": [
                    {"title": "A", "epistemic_move": "TOY_PROBE", "niche_tag": "a", "hypothesis": "A hyp"},
                    {"title": "B", "epistemic_move": "TOY_PROBE", "niche_tag": "b", "hypothesis": "B hyp"},
                ],
            }
        if req.role == "explorer" and data["branch"]["id"] == "B-002":
            b_started.set()
            await b_release.wait()
            return {"outcome": "CONTINUE", "summary_markdown": "B finished later"}
        if req.role == "explorer" and data["branch"]["id"] == "B-001":
            await b_started.wait()
            return {"outcome": "DEAD_END", "summary_markdown": "A failed on single peak"}
        if req.role == "harvester":
            return {"candidate_cards": []}
        if req.role == "scope_lead":
            a_lead_called.set()
            return {
                "summary_markdown": "A direction lead reacted immediately while B runs",
                "actions": [],
                "handled_event_ids": [i["event_id"] for i in data["inbox"]],
            }
        if req.role == "director" and data.get("step") == "REVIEW":
            return {"completed": True, "summary_markdown": "done"}
        return {"outcome": "CONTINUE", "summary_markdown": "ok"}

    m = load_manifest(root)
    m.execution.max_iterations = 2
    (root / "manifest.yaml").write_bytes(manifest_bytes(m))
    runner = Runner(root, MockBackend(respond), MachineConfig(tools={"max_parallel_workers": 5}))
    run_task = asyncio.create_task(runner.run())
    try:
        # Scope lead for A MUST fire BEFORE B is released!
        await asyncio.wait_for(a_lead_called.wait(), timeout=6)
        assert not b_release.is_set()
    finally:
        b_release.set()
        res = await asyncio.wait_for(run_task, timeout=8)
    assert res["status"] == "PAUSED"
    assert any(role == "scope_lead" and bid == "B-001" for role, bid, _ in calls)


async def test_execution_dependency_cycle_and_any_all_guard(capsule):
    with closing(connect(capsule)) as db, transaction(db):
        ensure_global_scope(db)
        for tid in ("T1", "T2", "T3"):
            db.execute(
                "INSERT INTO tasks(task_id, owner_scope_id, status, created_at, updated_at) VALUES(?, 'S-GLOBAL', 'READY', '2026-01-01', '2026-01-01')",
                (tid,),
            )
        # Mandatory guard forbidden inside ANY.
        with pytest.raises(ValueError, match="Mandatory"):
            add_dependency(db, "T1", "S-GLOBAL", "g1", "ANY", "claim", "C1", is_mandatory_guard=True)
        # Cycle rejection.
        add_dependency(db, "T1", "S-GLOBAL", "g1", "ALL", "task", "T2")
        with pytest.raises(ValueError, match="cycle"):
            add_dependency(db, "T2", "S-GLOBAL", "g1", "ALL", "task", "T1")
        # ANY group wakes when one satisfies, escalates if all fail.
        add_dependency(db, "T3", "S-GLOBAL", "alt", "ANY", "search_job", "S1")
        add_dependency(db, "T3", "S-GLOBAL", "alt", "ANY", "search_job", "S2")
        assert evaluate_task_dependencies(db, "T3")[0] == "WAITING"
        notify_target_resolved(db, "search_job", "S1", "FAILED")
        assert evaluate_task_dependencies(db, "T3")[0] == "WAITING"
        notify_target_resolved(db, "search_job", "S2", "FAILED")
        assert evaluate_task_dependencies(db, "T3")[0] == "UNSATISFIABLE"


async def test_search_job_dedup_subscriber_cancel_and_unavailable_not_refuted(tmp_path):
    root = create_capsule(tmp_path / "srch.arproj", _v2_manifest())
    with closing(connect(root)) as db:
        with transaction(db):
            ensure_global_scope(db)
            spec = SearchJobSpec(query="compact resolvent", allowed_sources=["exa"])
            j1 = request_search(db, project_id="p1", scope_id="S-GLOBAL", task_id=None, spec=spec)
            j2 = request_search(db, project_id="p1", scope_id="S-B", task_id=None, spec=spec)
            assert j2["joined_inflight"] is True and j1["job_id"] == j2["job_id"]
            # Cancelling one subscriber leaves upstream running.
            c1 = cancel_search_subscription(db, j1["job_id"], "S-GLOBAL")
            assert not c1["upstream_cancelled"] and c1["remaining_active_subscribers"] == 1
        ctx = Context(root, db, load_manifest(root), MachineConfig())
        out = await execute_search_job(ctx, j1["job_id"])
        assert out["status"] == "UNAVAILABLE"  # exa disabled -> NOT refuted!
        assert db.execute("SELECT event_type FROM events WHERE event_type='SEARCH_JOB_COMPLETED'").fetchone()


async def test_manuscript_excludes_contested_claim_and_flags_late_challenge(tmp_path):
    root = create_capsule(tmp_path / "paper.arproj", _v2_manifest())
    script = root / "branches/B-001/scripts/p.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(b"assert 1 == 1")
    import hashlib

    sha = hashlib.sha256(b"assert 1 == 1").hexdigest()
    from autoresearch.models.tree import BranchNode
    from autoresearch.storage.capsule import insert_branch

    with closing(connect(root)) as db:
        with transaction(db):
            insert_branch(
                root,
                db,
                BranchNode(id="B-001", title="B", epistemic_move="TOY_PROBE", niche_tag="n", hypothesis="h"),
            )
            for cid in ("L2-001", "L2-002"):
                card = BlackboardCard(
                    id=cid,
                    tier="L2",
                    card_type="lemma",
                    title=cid,
                    statement=f"Statement {cid}",
                    source_branch_id="B-001",
                    verification_status="CRITIC_APPROVED",
                    repro_script_uri="capsule://branches/B-001/scripts/p.py",
                    verification_evidence={
                        "sandbox": {"exit_code": 0, "script_sha256": sha},
                        "critic": {"fresh_context": True, "model": "m", "verdict": "PROMOTE_L2"},
                    },
                    provenance_backend="codex_cli",
                    provenance_model="pinned-1",
                )
                promote_card(root, db, card)
                register_claim(db, cid, cid, card.statement, validity_status="VALID")
            open_challenge(db, "L2-001", 1, "test", "scope", severity="CRITICAL")

        async def respond(spec, req):
            data = json.loads(req.prompt)
            ids = {c["id"] for c in data["cards"]}
            assert "L2-001" not in ids and "L2-002" in ids
            assert data["disputed_or_retracted_claims"][0]["id"] == "L2-001"
            # Simulate a late critical challenge arriving on L2-002 mid-writing!
            open_challenge(db, "L2-002", 1, "late-probe", "scope", severity="CRITICAL")
            return {"main_tex": r"\documentclass{article}\begin{document}OK\end{document}"}

        ctx = Context(root, db, load_manifest(root), MachineConfig(), MockBackend(respond))
        res = await write_manuscript(ctx)
        assert res["excluded_disputed_count"] == 1
        assert res["affected_by_late_challenge"] is True
        assert res["late_challenged_claims"] == ["L2-002"]


def test_v1_to_v2_migration_backup_and_rest_api(tmp_path):
    root = create_capsule(tmp_path / "legacy.arproj", _v2_manifest())
    # Force legacy schema_version=1 & user_version=1 state.
    m = load_manifest(root)
    m.schema_version = 1
    m.execution.architecture.mode = "v1_legacy"
    (root / "manifest.yaml").write_bytes(manifest_bytes(m))
    with closing(sqlite3.connect(root / "state.sqlite")) as raw:
        raw.execute("PRAGMA user_version = 1")
        raw.commit()

    report = backup_and_upgrade_capsule(root, target_mode="v2_hierarchical")
    assert report["from_version"] == 1 and report["to_version"] == 2
    assert ZipFile(report["backup_path"]).testzip() is None
    verify_dir = tmp_path / "verify_backup"
    with ZipFile(report["backup_path"]) as zf:
        zf.extractall(verify_dir)
    extracted_root = verify_dir / root.name
    with closing(sqlite3.connect(extracted_root / "state.sqlite")) as bdb:
        assert bdb.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "schema_version: 1" in (extracted_root / "manifest.yaml").read_text(encoding="utf8")
    assert load_manifest(root).schema_version == 2
    assert load_manifest(root).execution.architecture.mode == "v2_hierarchical"

    register_project(root)
    pid = load_manifest(root).project_id
    with TestClient(create_app()) as client:
        ov = client.get(f"/api/projects/{pid}/v2/overview").json()
        assert ov["architecture"]["mode"] == "v2_hierarchical"
        assert ov["accounting_boundary"]["boundary"] == "project_only"
        assert client.get(f"/api/projects/{pid}/v2/scopes").status_code == 200
        assert client.get(f"/api/projects/{pid}/v2/inbox").status_code == 200
        assert client.get(f"/api/projects/{pid}/v2/claims").status_code == 200
        assert client.get(f"/api/projects/{pid}/v2/search-jobs").status_code == 200
        assert client.get(f"/api/projects/{pid}/v2/eval-history").status_code == 200
        assert client.get(f"/api/projects/{pid}/v2/acceptance").status_code == 200
        assert client.get(f"/api/projects/{pid}/v2/decisions").status_code == 200
        assert client.get("/api/system/v2/ledger").status_code == 200
        # Test V2 scope handoff endpoint.
        ho = client.post(
            f"/api/projects/{pid}/v2/scopes/S-GLOBAL/handoff",
            json={"new_owner": "lead-2", "reason": "test"},
        )
        assert ho.status_code == 200 and ho.json()["to_epoch"] == 2
        with closing(connect(root)) as db:
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            assert decode_row(db.execute("SELECT * FROM scopes WHERE scope_id='S-GLOBAL'").fetchone())["owner_epoch"] == 2


async def test_plan_a_v2_planner_single_coordinator_mode(tmp_path):
    root = create_capsule(tmp_path / "plana.arproj", _v2_manifest("v2_planner"))
    calls = []

    async def respond(spec, req):
        data = json.loads(req.prompt)
        calls.append((req.role, data.get("step")))
        if req.role == "director" and data.get("step") == "AXIOM_INIT":
            return {
                "initial_axioms": [],
                "known_barriers": [],
                "hidden_assumptions": [],
                "branches": [
                    {"title": "A", "epistemic_move": "TOY_PROBE", "niche_tag": "a", "hypothesis": "A hyp"},
                    {"title": "B", "epistemic_move": "TOY_PROBE", "niche_tag": "b", "hypothesis": "B hyp"},
                ],
            }
        if req.role == "explorer":
            return {"outcome": "DEAD_END", "summary_markdown": "obstructed"}
        if req.role == "harvester":
            return {"candidate_cards": []}
        if req.role == "director" and data.get("step") == "SCOPE_DECIDE":
            return {
                "summary_markdown": "global planner handled inbox",
                "actions": [],
                "handled_event_ids": [i["event_id"] for i in data["inbox"]],
            }
        if req.role == "director" and data.get("step") == "REVIEW":
            return {"completed": True, "summary_markdown": "plan A complete"}
        return {"outcome": "CONTINUE", "summary_markdown": "ok"}

    runner = Runner(root, MockBackend(respond), MachineConfig(tools={"max_parallel_workers": 4}))
    res = await asyncio.wait_for(runner.run(), timeout=8)
    assert res["status"] == "COMPLETED"
    assert ("director", "SCOPE_DECIDE") in calls
    assert not any(role == "scope_lead" for role, _ in calls)
    with closing(connect(root)) as db:
        assert db.execute("SELECT count(*) FROM scopes WHERE depth > 0").fetchone()[0] == 0


async def test_direct_handoff_bypasses_organizer(tmp_path):
    from autoresearch.engine import native
    from autoresearch.engine.progress import Progress
    from autoresearch.models.tree import BranchNode
    from autoresearch.models.verdicts import ExplorerOutput
    from autoresearch.storage.capsule import insert_branch, resolve_uri

    root = create_capsule(tmp_path / "handoff.arproj", _v2_manifest("v2_hierarchical"))
    calls = []

    async def respond(spec, req):
        calls.append(req.role)
        raise AssertionError("Organizer must not be called when direct handoff is valid")

    with closing(connect(root)) as db:
        with transaction(db):
            insert_branch(
                root,
                db,
                BranchNode(id="B-001", title="A", epistemic_move="TOY_PROBE", niche_tag="a", hypothesis="h"),
            )
            work = resolve_uri(root, "capsule://branches/B-001/draft")
            work.mkdir(parents=True, exist_ok=True)
            handoff = work / "handoff" / "result.json"
            handoff.parent.mkdir(parents=True, exist_ok=True)
            handoff.write_text(
                json.dumps(
                    {
                        "schema": "research-result/v2",
                        "result": {
                            "task_outcome": "partial",
                            "question": "h",
                            "observed": ["checked finite grid"],
                            "interpretation": "direct structured result",
                            "summary_markdown": "direct ok",
                        },
                    }
                ),
                encoding="utf8",
            )
            ctx = Context(root, db, load_manifest(root), MachineConfig(), MockBackend(respond))
            ctx.progress = Progress(ctx, None, "B-001")
            ctx.progress.start("branch", "B-001")
            # Pre-seed saved report receipt so native.execute goes straight to handoff check.
            report_path = resolve_uri(root, "capsule://branches/B-001/research/r1/report.md")
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_bytes = b"# Direct report"
            report_path.write_bytes(report_bytes)
            import hashlib

            ctx.progress.step["research"] = {
                "explorer/B-001": {
                    "report_uri": "capsule://branches/B-001/research/r1/report.md",
                    "sha256": hashlib.sha256(report_bytes).hexdigest(),
                    "files": [],
                }
            }
        out = await native.execute(ctx, "explorer", {}, ExplorerOutput, work, "B-001", "inst")
        assert isinstance(out, ExplorerOutput)
        assert out.summary_markdown == "direct ok"
        assert calls == []
        assert db.execute("SELECT 1 FROM events WHERE event_type='DIRECT_HANDOFF_ACCEPTED'").fetchone()


async def test_single_task_cancel_does_not_halt_siblings(tmp_path):
    root = create_capsule(tmp_path / "cancel.arproj", _v2_manifest("v2_hierarchical"))
    both_started = asyncio.Event()
    started = set()
    b1_hold = asyncio.Event()
    b2_release = asyncio.Event()

    async def respond(spec, req):
        data = json.loads(req.prompt)
        if req.role == "director" and data.get("step") == "AXIOM_INIT":
            return {
                "initial_axioms": [],
                "known_barriers": [],
                "hidden_assumptions": [],
                "branches": [
                    {"title": "A", "epistemic_move": "TOY_PROBE", "niche_tag": "a", "hypothesis": "A hyp"},
                    {"title": "B", "epistemic_move": "TOY_PROBE", "niche_tag": "b", "hypothesis": "B hyp"},
                ],
            }
        if req.role == "explorer":
            bid = data["branch"]["id"]
            started.add(bid)
            if {"B-001", "B-002"} <= started:
                both_started.set()
            if bid == "B-001":
                await b1_hold.wait()
                return {"outcome": "CONTINUE", "summary_markdown": "should be cancelled"}
            await b2_release.wait()
            return {"outcome": "DEAD_END", "summary_markdown": "B completed cleanly"}
        if req.role == "harvester":
            return {"candidate_cards": []}
        if req.role == "scope_lead":
            return {
                "summary_markdown": "ack",
                "actions": [],
                "handled_event_ids": [i["event_id"] for i in data["inbox"]],
            }
        if req.role == "director" and data.get("step") == "REVIEW":
            return {"completed": True, "summary_markdown": "done"}
        return {"outcome": "CONTINUE", "summary_markdown": "ok"}

    runner = Runner(root, MockBackend(respond), MachineConfig(tools={"max_parallel_workers": 5}))
    run_task = asyncio.create_task(runner.run())
    try:
        await asyncio.wait_for(both_started.wait(), timeout=6)
        assert runner.cancel_task("T-B-001") is True
        await asyncio.sleep(0.05)
        b2_release.set()
        res = await asyncio.wait_for(run_task, timeout=8)
    finally:
        b1_hold.set()
        b2_release.set()
    assert res["status"] != "PAUSED_ON_ERROR"
    with closing(connect(root)) as db:
        t1 = db.execute("SELECT status FROM tasks WHERE task_id='T-B-001'").fetchone()[0]
        t2 = db.execute("SELECT status FROM tasks WHERE task_id='T-B-002'").fetchone()[0]
        assert t1 == "CANCELLED"
        assert t2 == "CLOSED"


def test_v2_cli_new_and_migrate(tmp_path):
    from autoresearch.cli import main

    ws = tmp_path / "ws"
    ws.mkdir()
    assert (
        main(
            [
                "new",
                "cli_plana",
                "--workspace",
                str(ws),
                "--statement",
                "Test Plan A",
                "--model",
                "pinned-1",
                "--architecture",
                "v2_planner",
            ]
        )
        == 0
    )
    plana_root = ws / "cli_plana.arproj"
    assert load_manifest(plana_root).execution.architecture.mode == "v2_planner"
    assert load_manifest(plana_root).schema_version == 2

    # Create a V1 capsule and migrate via CLI.
    v1_root = create_capsule(tmp_path / "cli_v1.arproj", _v2_manifest("v1_legacy"))
    m = load_manifest(v1_root)
    m.schema_version = 1
    m.execution.architecture.mode = "v1_legacy"
    (v1_root / "manifest.yaml").write_bytes(manifest_bytes(m))
    with closing(sqlite3.connect(v1_root / "state.sqlite")) as raw:
        raw.execute("PRAGMA user_version = 1")
        raw.commit()

    assert main(["migrate", str(v1_root), "--mode", "v2_hierarchical"]) == 0
    assert load_manifest(v1_root).schema_version == 2
    assert load_manifest(v1_root).execution.architecture.mode == "v2_hierarchical"
