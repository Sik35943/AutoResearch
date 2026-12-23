"""Offline model fixtures, real disk, SQLite, process isolation and scientific sandbox."""

import asyncio
import json
from contextlib import closing

import pytest
from filelock import Timeout

from autoresearch.backends.base import BackendError, BackendErrorKind
from autoresearch.backends.mock import MockBackend
from autoresearch.config import MachineConfig
from autoresearch.engine.runner import Runner
from autoresearch.storage.capsule import create_capsule, load_manifest, manifest_bytes, resolve_uri
from autoresearch.storage.db import connect, decode_row

INIT = {
    "initial_axioms": ["A"],
    "known_barriers": ["boundary"],
    "hidden_assumptions": ["finite"],
    "branches": [
        {
            "title": "B",
            "epistemic_move": "REFORMULATION",
            "niche_tag": "dual",
            "hypothesis": "Use a bound",
        },
        {
            "title": "A",
            "epistemic_move": "TOY_PROBE",
            "niche_tag": "small",
            "hypothesis": "Build a bound",
        },
    ],
}
WAIT = {
    "outcome": "BLOCKED_NEEDS_WANT",
    "summary_markdown": "Need a bridge.",
    "want_items": [{"title": "Bound", "formal_gap": "sharp bound", "keywords": ["sharp bound"]}],
}
LEMMA = {
    "tier": "L2",
    "title": "Sharp bound",
    "statement": "For $0\\leq n\\leq 4$ integral, $n^2\\leq16$.",
    "card_type": "lemma",
    "repro_script": "assert max(i*i for i in range(5))==16\nprint('checked')",
}
SUBMIT = {
    "outcome": "SUBMIT_CANDIDATE",
    "summary_markdown": "private derivation 1415",
    "candidate_cards": [LEMMA],
}
YES = {"verdict": "PROMOTE_L2", "reason": "Exhaustive enumeration of the finite domain"}
DEAD = {"outcome": "DEAD_END", "summary_markdown": "zero denominator"}
HARVEST = {
    "candidate_cards": [
        {
            "tier": "L_NEG",
            "title": "Singular",
            "statement": "Zero denominator at 0",
            "card_type": "obstruction",
        }
    ]
}
REVIEW = {"completed": True, "summary_markdown": "Bound certified."}


@pytest.fixture
def project(tmp_path, manifest):
    # Legacy V1 orchestration regression test
    manifest.execution.architecture.mode = "v1_legacy"
    manifest.execution.enabled_tools.exa_search = False
    manifest.execution.enabled_tools.latex_compile = False
    manifest.model_policy = manifest.model_policy.model_copy(
        update={
            "role_overrides": manifest.model_policy.role_overrides.model_copy(
                update={
                    "critic": manifest.model_policy.default.model_copy(update={"model": "red-team"})
                }
            )
        }
    )
    return create_capsule(tmp_path / "example.arproj", manifest)


def runner(project, backend):
    return Runner(project, backend, MachineConfig())


async def test_wake_synthesis_and_harvest(project):
    def respond(spec, req):
        data = json.loads(req.prompt)
        if req.role == "director":
            return INIT if data["step"] == "AXIOM_INIT" else REVIEW
        if req.role == "critic":
            assert spec.model == "red-team"
            assert "private derivation" not in req.prompt and "previous_notes" not in data
            assert not list(req.workdir.iterdir()) and not req.workdir.is_relative_to(project)
            assert data["sandbox"]["stdout"].strip() == "checked"
            return YES
        if req.role == "harvester":
            assert "zero denominator" in data["private_notes"]
            return HARVEST
        if req.role == "synthesizer":
            assert len(data["parents"]) == 2
            assert data["cards"][0]["id"] == "L2-001"
            return {
                "outcome": "SUBMIT_CANDIDATE",
                "summary_markdown": "Combine",
                "candidate_cards": [
                    {
                        "tier": "L1",
                        "title": "Combined",
                        "statement": "Check equality.",
                        "card_type": "conjecture",
                        "depends_on": ["L2-001"],
                    }
                ],
            }
        if data["branch"]["title"] == "A":
            return SUBMIT
        return WAIT if not data["cards"] else DEAD

    mock = MockBackend(respond)
    report = await runner(project, mock).run()
    assert report["status"] == "COMPLETED", report["last_error_message"]
    assert report["iteration"] == 4
    assert load_manifest(project).problem.initial_axioms == ["A"]
    with closing(connect(project)) as db:
        events = [r[0] for r in db.execute("SELECT event_type FROM events ORDER BY seq")]
        assert (
            events.index("WANT_CREATED")
            < events.index("CARD_PROMOTED")
            < events.index("WANT_MATCHED")
            < events.index("BRANCH_WOKEN")
        )
        assert "HARVESTED" in events and "DIRECTOR_REVIEW" in events
        assert tuple(
            db.execute(
                "SELECT status,satisfied_by_card_id FROM want_items WHERE id='WANT-001'"
            ).fetchone()
        ) == ("SATISFIED", "L2-001")
        assert db.execute("SELECT status FROM branches WHERE id='B-001'").fetchone()[0] == "PRUNED"
        assert (
            db.execute("SELECT status FROM branches WHERE epistemic_move='SYNTHESIS'").fetchone()[0]
            == "SOLVED"
        )
        assert {r[0] for r in db.execute("SELECT id FROM blackboard_cards")} == {
            "L2-001",
            "NEG-001",
            "L1-001",
        }
        assert (
            db.execute(
                "SELECT depends_on_id FROM card_dependencies WHERE card_id='L1-001'"
            ).fetchone()[0]
            == "L2-001"
        )
        card = decode_row(db.execute("SELECT * FROM blackboard_cards WHERE id='L2-001'").fetchone())
        assert card["verification_evidence"]["critic"]["fresh_context"]
        assert resolve_uri(project, card["repro_script_uri"]).read_text() == LEMMA["repro_script"]


async def test_failfast_batch_and_resume_exact_pin(project):
    error = BackendError(
        BackendErrorKind.RATE_LIMITED, "HTTP 429", "codex_cli", "red-team", "too many requests", 42
    )
    batch = {**SUBMIT, "candidate_cards": [{**LEMMA, "tier": "L1"}, LEMMA]}
    backend = MockBackend([INIT, WAIT, batch, error])
    report = await runner(project, backend).run()
    assert report["status"] == "PAUSED_ON_ERROR" and report["iteration"] == 1
    with closing(connect(project)) as db:
        assert not db.execute("SELECT * FROM blackboard_cards").fetchall()
        assert not list((project / "blackboard" / "L2").glob("*"))
        assert (
            db.execute("SELECT status FROM branches WHERE id='B-002'").fetchone()[0]
            == "INTERRUPTED"
        )
        log = decode_row(db.execute("SELECT * FROM events ORDER BY seq DESC LIMIT 1").fetchone())
        assert log["event_type"] == "RUN_HALTED_ON_ERROR"
        assert log["payload"] == {
            "kind": "rate_limited",
            "message": "HTTP 429",
            "backend": "codex_cli",
            "model": "red-team",
            "reasoning_effort": "medium",
            "exit_code": 42,
            "stderr": "too many requests",
        }
    assert "private derivation" in (project / "branches/B-002/notes.md").read_text()
    with pytest.raises(ValueError, match="resume"):
        await runner(project, backend).run()
    original = load_manifest(project)
    path = project / "manifest.yaml"
    path.write_bytes(manifest_bytes(original).replace(b"red-team", b"downgrade"))
    report = await runner(project, backend).resume()
    assert report["status"] == "PAUSED_ON_ERROR" and len(backend.calls) == 4
    original.execution.max_iterations = 2
    path.write_bytes(manifest_bytes(original))
    retry = MockBackend([YES])
    report = await runner(project, retry).resume()
    assert report["iteration"] == 2 and report["status"] == "PAUSED", report["last_error_message"]
    assert [spec.model for spec, req in retry.calls] == ["red-team"]
    assert json.loads(retry.calls[0][1].prompt)["candidate"]["title"] == LEMMA["title"]
    with closing(connect(project)) as db:
        assert [
            tuple(r)
            for r in db.execute("SELECT source_branch_id,tier FROM blackboard_cards ORDER BY rowid")
        ] == [("B-002", "L1"), ("B-002", "L2")]
    assert (project / "blackboard/L2/L2-001.md").exists()


async def test_pause_single_writer_and_crash_recovery(project):
    entered = asyncio.Event()
    proceed = asyncio.Event()

    async def respond(spec, req):
        if req.role == "director":
            return INIT
        entered.set()
        await proceed.wait()
        return {"outcome": "CONTINUE", "summary_markdown": "checkpoint"}

    active = runner(project, MockBackend(respond))
    task = asyncio.create_task(active.run())
    await asyncio.wait_for(entered.wait(), 5)
    with pytest.raises(Timeout):
        await runner(project, MockBackend([])).run()
    assert active.pause()["status"] == "PAUSING"
    proceed.set()
    paused = await task
    assert paused["status"] == "PAUSED" and paused["iteration"] == 1
    with closing(connect(project)) as db:
        db.execute("UPDATE run_state SET status='RUNNING'")
        db.execute("UPDATE branches SET status='ACTIVE' WHERE id='B-002'")
    second = runner(project, MockBackend([DEAD, HARVEST, DEAD, HARVEST, REVIEW]))
    report = await second.resume()
    assert report["status"] == "COMPLETED" and report["iteration"] == 3, report[
        "last_error_message"
    ]


async def test_manuscript_error_resumes_manuscript(project):
    error = BackendError(BackendErrorKind.QUOTA_EXHAUSTED, "quota", "codex_cli", "pinned-1")
    mock = MockBackend(
        [error, {"main_tex": r"\documentclass{article}\begin{document}OK\end{document}"}]
    )
    assert (await runner(project, mock).manuscript())["status"] == "PAUSED_ON_ERROR"
    report = await runner(project, mock).resume()
    assert report["status"] == "IDLE", report["last_error_message"]
    assert [req.role for spec, req in mock.calls] == ["manuscript"] * 2
    assert list((project / "artifacts").glob("*/main.tex"))


async def test_tool_turns_and_director_pruning(project):
    """One tool request must not count as an exploration iteration."""
    calls = 0
    received = []

    def reply(spec, req):
        nonlocal calls
        data = json.loads(req.prompt)
        if req.role == "director" and data["step"] == "AXIOM_INIT":
            return INIT
        if req.role == "director":
            return {**REVIEW, "prune": ["B-002"]}
        if req.role == "harvester":
            return HARVEST
        calls += 1
        if calls == 1:
            return {"tool_call": {"name": "python_sandbox", "input": "print(21*2)"}}
        if data["tool_results"]:
            assert "42" in data["tool_results"][0]["result"]
            received.append(data["branch"]["id"])
        return {"outcome": "CONTINUE", "summary_markdown": "Draft only"}

    report = await runner(project, MockBackend(reply)).run()
    assert report["status"] == "COMPLETED", report["last_error_message"]
    assert received == ["B-001"]
    assert report["iteration"] in (4, 5) and calls == report["iteration"] + 1
    with closing(connect(project)) as db:
        assert db.execute("SELECT status FROM branches WHERE id='B-002'").fetchone()[0] == "PRUNED"
        assert db.execute("SELECT tier FROM blackboard_cards").fetchone()[0] == "L_NEG"


async def test_agent_cannot_persist_host_credentials(project, monkeypatch):
    token = "unshareable-sandbox-credential"
    monkeypatch.setenv("OPENAI_API_KEY", token)
    output = {**SUBMIT, "candidate_cards": [{**LEMMA, "statement": token}]}
    result = await runner(project, MockBackend([INIT, output])).run()
    assert result["status"] == "PAUSED_ON_ERROR"
    assert result["last_error_code"] == "schema_violation"
    assert all(
        token.encode() not in path.read_bytes() for path in project.rglob("*") if path.is_file()
    )
