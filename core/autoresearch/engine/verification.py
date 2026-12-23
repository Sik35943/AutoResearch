"""Deduplicated verification job scheduling and EvidenceBundle capture (§12.4, §13.3, §17, V01-V02)."""

import hashlib
import json
import platform
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

from ..config import gpu_summary
from ..storage.db import decode_row, emit, utcnow


def build_verification_action_key(
    finding_id: str,
    revision: int,
    rule_version: str,
    evidence_bundle_hash: str,
    purpose: str,
    replicate_id: str,
) -> str:
    """Stable action key deduplicating redeliveries/early+final reports while keeping distinct replicates (§13.3)."""
    payload = json.dumps(
        [finding_id, int(revision), rule_version, evidence_bundle_hash, purpose, replicate_id],
        ensure_ascii=False,
    )
    return "verify:" + hashlib.sha256(payload.encode("utf8")).hexdigest()[:32]


def enqueue_verification(
    db: sqlite3.Connection,
    *,
    finding_id: str,
    revision: int = 1,
    rule_version: str = "v2",
    evidence_bundle_hash: str = "",
    purpose: str = "verify_finding",
    replicate_id: str = "rep-1",
    card_id: str | None = None,
    challenge_id: str | None = None,
) -> dict:
    """Insert a deduplicated verification job, returning existing job if action_key matches."""
    action_key = build_verification_action_key(
        finding_id, revision, rule_version, evidence_bundle_hash, purpose, replicate_id
    )
    existing = db.execute(
        "SELECT * FROM verification_jobs WHERE action_key=?", (action_key,)
    ).fetchone()
    if existing:
        return {**decode_row(existing), "deduplicated": True}
    job_id = f"VER-{uuid4().hex[:10]}"
    now = utcnow()
    db.execute(
        """INSERT INTO verification_jobs(
            job_id, action_key, finding_id, finding_revision, rule_version,
            evidence_bundle_hash, purpose, replicate_id, card_id, challenge_id,
            status, created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)""",
        (
            job_id,
            action_key,
            finding_id,
            int(revision),
            rule_version,
            evidence_bundle_hash,
            purpose,
            replicate_id,
            card_id,
            challenge_id,
            now,
            now,
        ),
    )
    emit(
        db,
        "VERIFICATION_ENQUEUED",
        {
            "job_id": job_id,
            "finding_id": finding_id,
            "revision": revision,
            "replicate_id": replicate_id,
            "purpose": purpose,
        },
    )
    row = db.execute("SELECT * FROM verification_jobs WHERE job_id=?", (job_id,)).fetchone()
    return {**decode_row(row), "deduplicated": False}


def _dependency_versions() -> dict[str, str]:
    versions = {"python": sys.version.split()[0]}
    for pkg in ("numpy", "scipy", "sympy", "mpmath", "matplotlib"):
        mod = sys.modules.get(pkg)
        if mod is not None and hasattr(mod, "__version__"):
            versions[pkg] = str(mod.__version__)
    return versions


def capture_evidence_bundle(
    root: Path,
    *,
    script_uri: str | None = None,
    script_sha256: str | None = None,
    sandbox_result: dict | None = None,
    config=None,
    seed: int | str | None = None,
    stop_condition: str | None = None,
    input_hashes: dict[str, str] | None = None,
    command_spec: str | None = None,
) -> dict:
    """Capture reproducibility metadata, explicitly marking unavailable fields in missing_fields."""
    sandbox_mode = getattr(getattr(config, "tools", None), "sandbox_mode", None)
    docker_image = (
        getattr(getattr(config, "tools", None), "docker_image", None)
        if sandbox_mode == "docker"
        else None
    )
    deps = _dependency_versions()
    hw = f"{platform.platform()}; {gpu_summary()}"
    env_raw = json.dumps(
        {
            "platform": platform.platform(),
            "python": deps.get("python"),
            "sandbox_mode": sandbox_mode,
            "docker_image": docker_image,
            "deps": deps,
        },
        sort_keys=True,
    )
    env_fp = hashlib.sha256(env_raw.encode("utf8")).hexdigest()[:16]
    artifact_uris = [
        b.get("blob_uri")
        for b in (sandbox_result or {}).get("blobs", [])
        if isinstance(b, dict) and b.get("blob_uri")
    ]
    missing = []
    if script_sha256 is None:
        missing.append("script_sha256")
    if input_hashes is None:
        missing.append("input_hashes")
    if seed is None:
        missing.append("seed")
    if stop_condition is None:
        missing.append("stop_condition")
    if command_spec is None:
        missing.append("command_spec")
    return {
        "input_hashes": input_hashes or {},
        "script_uri": script_uri,
        "script_sha256": script_sha256,
        "env_fingerprint": env_fp,
        "sandbox_mode": sandbox_mode,
        "docker_image": docker_image,
        "dependency_versions": deps,
        "hardware_summary": hw,
        "command_spec": command_spec,
        "seed": seed,
        "stop_condition": stop_condition,
        "artifact_uris": artifact_uris,
        "missing_fields": missing,
    }
