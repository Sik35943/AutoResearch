"""Use actual probe processes. Stub only the independent reviewer's responses."""

import json
from contextlib import closing
from hashlib import sha256
from types import SimpleNamespace

import pytest

from autoresearch.backends.base import BackendError, BackendErrorKind
from autoresearch.config import MachineConfig
from autoresearch.engine.critic import evaluate
from autoresearch.models.blackboard import BlackboardCard
from autoresearch.models.manifest import ModelPolicy
from autoresearch.models.tree import BranchNode
from autoresearch.models.verdicts import CandidateCard, CriticVerdict
from autoresearch.storage.blackboard_fs import promote_card
from autoresearch.storage.capsule import insert_branch, resolve_uri, to_uri
from autoresearch.storage.db import connect, transaction

PROOF = "assert (1 + 1) ** 2 == 4\nprint('probe-finished')\n"
APPROVE = CriticVerdict(verdict="PROMOTE_L2", reason="The equality is exact.")
REJECT = CriticVerdict(verdict="REJECT_TO_L_NEG", reason="Missing boundary condition.")


@pytest.fixture
def ctx(capsule, manifest):
    manifest.model_policy = ModelPolicy(
        default=manifest.model_policy.default,
        role_overrides={"critic": {"backend": "http_api", "model": "independent"}},
    )
    manifest.problem.statement = "private-project-instructions"
    with closing(connect(capsule)) as db:
        with transaction(db):
            for bid in ("B-001", "B-002"):
                insert_branch(
                    capsule,
                    db,
                    BranchNode(
                        id=bid,
                        title="Origin",
                        epistemic_move="TOY_PROBE",
                        niche_tag="arithmetic",
                        hypothesis="private-hypothesis",
                    ),
                )
        (capsule / "branches/B-001/notes.md").write_text("private-history", encoding="utf8")
        calls, answers = [], []

        async def ask(role, data, schema, workdir, branch_id=None):
            assert role == "critic" and schema is CriticVerdict
            assert workdir.is_dir() and not workdir.is_relative_to(capsule)
            assert workdir not in [path for path, _ in calls]
            assert not (workdir / "notes.md").exists()
            assert "private-" not in json.dumps(data)
            calls.append((workdir, data))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        yield SimpleNamespace(
            root=capsule,
            db=db,
            manifest=manifest,
            config=MachineConfig(),
            ask=ask,
            calls=calls,
            answers=answers,
        )


async def check(ctx, *, tier="L2", source=PROOF, uri=None, author="explorer"):
    card = CandidateCard(
        tier=tier,
        card_type="lemma",
        title="Square",
        statement="The square of two is four.",
        repro_script=source,
        repro_script_uri=uri,
    )
    result = await evaluate(ctx, "B-001", card, author, [{"id": "L2-123", "title": "prior-fact"}])
    assert not ctx.db.execute("SELECT id FROM blackboard_cards").fetchall()
    assert not list((ctx.root / "blackboard/L2").glob("*.md"))
    assert all(not path.exists() for path, _ in ctx.calls)
    return result


@pytest.mark.parametrize("from_file", [False, True])
async def test_promotion_has_reproducible_evidence_and_fresh_context(ctx, from_file):
    ctx.answers.append(APPROVE)
    if from_file:
        script = ctx.root / "branches/B-001/scripts/claim.py"
        script.write_bytes(PROOF.encode())
        result = await check(ctx, source=None, uri=to_uri(ctx.root, script), author="harvester")
    else:
        result = await check(ctx)
    assert len(ctx.calls) == 1
    payload = json.dumps(ctx.calls[0][1])
    for item in ("Square", "assert (1 + 1)", "probe-finished", "prior-fact"):
        assert item in payload
    card = BlackboardCard(id="L2-001", **result)
    assert card.tier == "L2" and card.provenance_model == "pinned-1"
    evidence = card.verification_evidence
    assert evidence["critic"]["model"] == "independent"
    assert evidence["sandbox"]["script_sha256"] == sha256(PROOF.encode()).hexdigest()
    assert resolve_uri(ctx.root, card.repro_script_uri).read_bytes() == PROOF.encode()
    with transaction(ctx.db):
        promote_card(ctx.root, ctx.db, card)
    assert resolve_uri(ctx.root, card.file_uri).exists()


@pytest.mark.parametrize(
    "uri", [None, "capsule://branches/B-002/scripts/other.py", "capsule://branches/B-001/notes.md"]
)
async def test_no_reproduction_from_missing_or_out_of_scope_uri(ctx, uri):
    (ctx.root / "branches/B-002/scripts/other.py").write_bytes(PROOF.encode())
    assert (await check(ctx, source=None, uri=uri))["tier"] == "L_NEG"
    assert not ctx.calls
    assert not ctx.db.execute("SELECT seq FROM events WHERE event_type='SANDBOX_RUN'").fetchall()


async def test_repro_failure_blocks_critic_and_promotion(ctx):
    result = await check(ctx, source="assert False, 'failure'")
    assert result["tier"] == "L_NEG" and not ctx.calls
    assert result["verification_evidence"]["sandbox"]["exit_code"] != 0


async def test_disabled_sandbox_never_bypasses_gate(ctx):
    ctx.manifest.execution.enabled_tools.python_sandbox = False
    result = await check(ctx)
    assert result["tier"] == "L_NEG" and not ctx.calls
    assert result["verification_evidence"]["sandbox"]["exit_code"] is None


async def test_inconsistent_repro_sources_fail_closed(ctx):
    path = ctx.root / "branches/B-001/scripts/claim.py"
    path.write_bytes(b"assert False")
    result = await check(ctx, source=PROOF, uri=to_uri(ctx.root, path))
    assert result["tier"] == "L_NEG" and not ctx.calls
    assert not ctx.db.execute("SELECT seq FROM events WHERE event_type='SANDBOX_RUN'").fetchall()


@pytest.mark.parametrize("tier", ["L1", "L_NEG"])
async def test_unverified_tier_never_promoted(ctx, tier):
    assert (await check(ctx, tier=tier, source=None))["tier"] == tier
    assert not ctx.calls


@pytest.mark.parametrize(
    "verdict, tier",
    [(REJECT, "L_NEG"), (CriticVerdict(verdict="DOWNGRADE_L1", reason="Empirical only"), "L1")],
)
async def test_adverse_verdict_wins_despite_successful_execution(ctx, verdict, tier):
    ctx.answers.append(verdict)
    result = await check(ctx)
    assert result["tier"] == tier and verdict.reason in json.dumps(result)


@pytest.mark.parametrize("second,expected", [(APPROVE, "L2"), (REJECT, "L_NEG"), (None, "L_NEG")])
async def test_probe_must_be_reviewed_before_promotion(ctx, second, expected):
    probe = APPROVE.model_copy(update={"counterexample_script": "print('counter-result')"})
    ctx.answers.extend([probe, second or probe])
    assert (await check(ctx))["tier"] == expected
    assert len(ctx.calls) == 2
    assert ctx.calls[1][1]["counterexample"]["stdout"].strip() == "counter-result"


async def test_failed_counterexample_probe_vetoes_approval(ctx):
    ctx.answers.append(APPROVE.model_copy(update={"counterexample_script": "assert False"}))
    assert (await check(ctx))["tier"] == "L_NEG"
    assert len(ctx.calls) == 1


async def test_critic_error_propagates_without_writing_to_board(ctx):
    ctx.answers.append(
        BackendError(BackendErrorKind.RATE_LIMITED, "429", "http_api", "independent")
    )
    with pytest.raises(BackendError, match="429"):
        await check(ctx)
    assert not ctx.db.execute("SELECT id FROM blackboard_cards").fetchall()
    assert not list((ctx.root / "blackboard").rglob("*.md"))
