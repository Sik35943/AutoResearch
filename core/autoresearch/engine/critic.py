"""Reproduce a candidate and request independent review before the caller's commit."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from ..models.verdicts import CandidateCard, CriticVerdict
from ..storage.capsule import portable_text, resolve_uri
from ..storage.db import atomic_write
from ..tools.formal_verifiers import verify_formal
from ..tools.python_sandbox import run_python
from ..tools.registry import run_blocking

_TOOLS = {".py": "python_sandbox", ".lean": "lean4", ".smt2": "z3"}


def _source(root: Path, prefix: str, candidate: CandidateCard) -> tuple[str, str]:
    source, extension = candidate.repro_script, ".py"
    if uri := candidate.repro_script_uri:
        if not uri.startswith(prefix):
            raise ValueError("Reproduction script must belong to this branch")
        path = resolve_uri(root, uri)
        extension = path.suffix.lower()
        if extension not in _TOOLS or not path.is_file():
            raise ValueError("Missing or unsupported reproduction script")
        # Preserve the exact bytes, including line endings, on each platform.
        content = path.read_bytes().decode("utf8")
        if source is not None and source != content:
            raise ValueError("Inline source differs from the referenced file")
        source = content
    if not source or not source.strip():
        raise ValueError("No reproduction script")
    return source, extension


async def _probe(ctx, branch_id, source, extension=".py") -> dict:
    if progress := getattr(ctx, "progress", None):
        progress.check(_TOOLS[extension], branch_id)
    limits = ctx.manifest.execution
    local = ctx.config.tools
    tool = _TOOLS[extension]
    if getattr(limits.enabled_tools, tool) is False:
        return {"exit_code": None, "stderr": f"{tool} disabled", "blobs": []}
    if tool == "python_sandbox":
        result = await run_blocking(
            run_python,
            ctx.root,
            branch_id,
            source,
            timeout_seconds=limits.sandbox_timeout_seconds,
            memory_mb=limits.sandbox_memory_mb,
            sandbox_mode=local.sandbox_mode,
            docker_image=local.docker_image,
        )
        return result.model_dump(mode="json")
    with TemporaryDirectory(prefix="ar-proof-") as folder:
        proof = await run_blocking(
            verify_formal, Path(folder), tool, source, limits.sandbox_timeout_seconds
        )
    return {
        **proof,
        "timed_out": proof["exit_code"] == 124,
        "blobs": [],
        "script_sha256": hashlib.sha256(source.encode()).hexdigest(),
    }


async def _review(ctx, branch_id, data) -> CriticVerdict:
    # Never start the critic in a workspace containing the author's private notes.
    with TemporaryDirectory(prefix="ar-critic-") as folder:
        return await ctx.ask("critic", data, CriticVerdict, Path(folder), branch_id)


def _reject(card, reason):
    card["verification_evidence"]["failure"] = reason
    card.update(
        tier="L_NEG",
        card_type="obstruction",
        verification_status="INVALIDATED",
        statement=f"**Verification failed.** {reason}\n\n**Proposed claim**\n\n{card['statement']}",
    )
    return card


async def evaluate(
    ctx, branch_id: str, candidate: CandidateCard, author_role: str, relevant: list[dict]
) -> dict:
    """Return card fields only. Backend errors propagate without committing any card."""
    policy = ctx.manifest.model_policy
    result_pins = getattr(ctx, "result_pins", {})
    author = result_pins.get(author_role) or policy.for_role(author_role, branch_id)
    evidence = {}
    card = {
        **candidate.model_dump(exclude={"depends_on", "repro_script", "repro_script_uri"}),
        "source_branch_id": branch_id,
        "verification_status": "UNVERIFIED",
        "verification_evidence": evidence,
        "provenance_backend": author.backend,
        "provenance_model": author.model,
        "artifact_blob_uris": [],
        "repro_script_uri": None,
    }
    target_l2 = candidate.tier == "L2"
    if not target_l2 and not (candidate.repro_script or candidate.repro_script_uri):
        return card

    prefix = f"capsule://branches/{branch_id}/scripts/"
    try:
        source, extension = _source(ctx.root, prefix, candidate)
    except ValueError as exc:
        return _reject(card, portable_text(str(exc), ctx.root))
    digest = hashlib.sha256(source.encode()).hexdigest()
    card["repro_script_uri"] = prefix + digest + extension
    if (
        not target_l2
        or extension != ".py"
        or not ctx.manifest.execution.enabled_tools.python_sandbox
    ):
        atomic_write(resolve_uri(ctx.root, card["repro_script_uri"]), source.encode())
    if not target_l2:
        return card

    sandbox = await _probe(ctx, branch_id, source, extension)
    evidence["sandbox"] = sandbox
    if sandbox["exit_code"] != 0 or sandbox.get("timed_out"):
        return _reject(
            card, f"Reproduction exited {sandbox['exit_code']}. {sandbox['stderr'][-2048:]}"
        )
    if sandbox["script_sha256"] != digest:
        return _reject(card, "Script hash mismatch")
    card["artifact_blob_uris"] = [blob["blob_uri"] for blob in sandbox["blobs"]]
    from .verification import capture_evidence_bundle

    evidence["bundle"] = capture_evidence_bundle(
        ctx.root,
        script_uri=card["repro_script_uri"],
        script_sha256=digest,
        sandbox_result=sandbox,
        config=ctx.config,
    )
    review_data = {
        "candidate": candidate.model_dump(exclude={"repro_script", "repro_script_uri"}),
        "repro_script": source,
        "sandbox": sandbox,
        "relevant_cards": relevant,
    }
    verdict = await _review(ctx, branch_id, review_data)
    critic = (result_pins.get("critic") or policy.for_role("critic", branch_id)).model_dump()
    critic["fresh_context"] = True
    evidence["critic"] = critic
    if script := verdict.counterexample_script:
        probe = await _probe(ctx, branch_id, script)
        if probe_hash := probe.get("script_sha256"):
            probe["script_uri"] = prefix + probe_hash + ".py"
        reason = portable_text(verdict.reason, ctx.root)
        evidence["counterexample"] = {**probe, "initial_verdict": verdict.verdict, "reason": reason}
        if probe["exit_code"] != 0 or probe.get("timed_out"):
            critic.update(verdict=verdict.verdict, reason=reason)
            return _reject(
                card, f"{reason}\n\nCounterexample probe failed. {probe['stderr'][-2048:]}"
            )
        # An exit code alone does not determine what a counterexample means.
        verdict = await _review(
            ctx,
            branch_id,
            {
                **review_data,
                "counterexample": {**probe, "source": script, "request_final_verdict_only": True},
            },
        )
        if "critic" in result_pins:
            critic.update(result_pins["critic"].model_dump())
        if verdict.counterexample_script:
            critic.update(verdict=verdict.verdict, reason=portable_text(verdict.reason, ctx.root))
            return _reject(card, "Counterexample review unresolved")

    critic.update(verdict=verdict.verdict, reason=portable_text(verdict.reason, ctx.root))
    if verdict.verdict == "REJECT_TO_L_NEG":
        return _reject(card, critic["reason"])
    if verdict.verdict == "DOWNGRADE_L1":
        card.update(tier="L1", verification_status="SANDBOX_PASSED")
    elif verdict.verdict == "PROMOTE_L2":
        card["verification_status"] = "CRITIC_APPROVED"
    else:
        raise ValueError("Unknown critic verdict")
    return card
