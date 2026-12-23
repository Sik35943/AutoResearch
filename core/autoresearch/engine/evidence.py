"""Evidence revisions, conjunctive/disjunctive support paths, challenges, context taint/revocation,
budgeted context assembly, scoped recall, and tree-wide evaluation access tracking (§14, §17.1, V04-V06, V10).
"""

import json
import sqlite3
from pathlib import Path
from uuid import uuid4

from ..storage.capsule import resolve_uri
from ..storage.db import decode_row, emit, utcnow
from ..storage.migrations import GLOBAL_SCOPE_ID
from .guardrails import checkpoint, get_checkpoint


def _parse_premise_ref(ref: str) -> tuple[str, int | None]:
    if "@" in ref:
        cid, rev_str = ref.rsplit("@", 1)
        if rev_str.isdigit():
            return cid, int(rev_str)
    return ref, None


def _latest_revision(db: sqlite3.Connection, claim_id: str) -> int | None:
    row = db.execute(
        "SELECT max(revision) FROM claim_revisions WHERE claim_id=?", (claim_id,)
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def get_claim(
    db: sqlite3.Connection, claim_id: str, revision: int | None = None
) -> dict | None:
    if revision is None:
        revision = _latest_revision(db, claim_id)
        if revision is None:
            return None
    row = db.execute(
        "SELECT * FROM claim_revisions WHERE claim_id=? AND revision=?",
        (claim_id, int(revision)),
    ).fetchone()
    return decode_row(row) if row else None


def _would_create_support_cycle(
    db: sqlite3.Connection, claim_id: str, premise_refs: list[str]
) -> bool:
    """DFS checking whether any premise transitively depends on claim_id."""
    stack = [_parse_premise_ref(ref)[0] for ref in premise_refs]
    seen = set()
    while stack:
        current = stack.pop()
        if current == claim_id:
            return True
        if current in seen:
            continue
        seen.add(current)
        rows = db.execute(
            "SELECT premise_refs_json FROM claim_supports WHERE claim_id=?",
            (current,),
        )
        for row in rows:
            for dep in json.loads(row[0] or "[]"):
                stack.append(_parse_premise_ref(dep)[0])
    return False


def add_support_path(
    db: sqlite3.Connection,
    claim_id: str,
    revision: int,
    premise_refs: list[str] | tuple[str, ...],
    *,
    source_group_id: str = "default",
    shared_calibration_refs: list[str] | tuple[str, ...] = (),
    support_id: str | None = None,
) -> str:
    """Add one conjunctive support path (AND over premise_refs). Multiple paths form OR."""
    premises = list(dict.fromkeys(premise_refs))
    if _would_create_support_cycle(db, claim_id, premises):
        raise ValueError(f"Support cycle detected involving {claim_id}")
    sid = support_id or f"SUP-{uuid4().hex[:10]}"
    now = utcnow()
    db.execute(
        """INSERT INTO claim_supports(
            support_id, claim_id, claim_revision, premise_refs_json,
            source_group_id, shared_calibration_refs_json, status, created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)""",
        (
            sid,
            claim_id,
            int(revision),
            json.dumps(premises, ensure_ascii=False),
            source_group_id,
            json.dumps(list(dict.fromkeys(shared_calibration_refs)), ensure_ascii=False),
            now,
            now,
        ),
    )
    return sid


def register_claim(
    db: sqlite3.Connection,
    claim_id: str,
    card_id: str | None,
    statement: str,
    *,
    revision: int = 1,
    claim_type: str = "analytic_formal",
    scope_conditions: list[str] | tuple[str, ...] = (),
    evidence_bundle: dict | None = None,
    supports: list[dict] | tuple[dict, ...] = (),
    verification_rule_version: str = "v2",
    validity_status: str = "VALID",
    task_namespace: str = "main",
) -> dict:
    now = utcnow()
    db.execute(
        """INSERT INTO claim_revisions(
            claim_id, revision, card_id, claim_type, statement, scope_conditions_json,
            evidence_bundle_json, verification_rule_version, validity_status, validity_epoch,
            task_namespace, created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
        ON CONFLICT(claim_id, revision) DO UPDATE SET
            card_id=excluded.card_id,
            statement=excluded.statement,
            scope_conditions_json=excluded.scope_conditions_json,
            evidence_bundle_json=excluded.evidence_bundle_json,
            validity_status=excluded.validity_status,
            updated_at=excluded.updated_at""",
        (
            claim_id,
            int(revision),
            card_id,
            claim_type,
            statement,
            json.dumps(list(scope_conditions), ensure_ascii=False),
            json.dumps(evidence_bundle or {}, ensure_ascii=False),
            verification_rule_version,
            validity_status,
            task_namespace,
            now,
            now,
        ),
    )
    for sup in supports:
        add_support_path(
            db,
            claim_id,
            revision,
            sup.get("premise_refs", []),
            source_group_id=sup.get("source_group_id", "default"),
            shared_calibration_refs=sup.get("shared_calibration_refs", []),
            support_id=sup.get("support_id"),
        )
    return get_claim(db, claim_id, revision)


def _revoked_calibrations(db: sqlite3.Connection) -> set[str]:
    return set(get_checkpoint(db, "invalidated_calibrations", []))


def has_valid_support_path(
    db: sqlite3.Connection,
    claim_id: str,
    revision: int | None = None,
    *,
    _visited: set[tuple[str, int]] | None = None,
) -> tuple[bool, list[str]]:
    """Return (True, valid_support_ids) if at least one ACTIVE support path holds recursively."""
    if revision is None:
        revision = _latest_revision(db, claim_id)
        if revision is None:
            return False, [f"unknown_claim:{claim_id}"]
    key = (claim_id, int(revision))
    visited = set() if _visited is None else set(_visited)
    if key in visited:
        return False, [f"cycle:{claim_id}@{revision}"]
    visited.add(key)

    supports = [
        decode_row(r)
        for r in db.execute(
            "SELECT * FROM claim_supports WHERE claim_id=? AND claim_revision=? ORDER BY support_id",
            (claim_id, int(revision)),
        )
    ]
    if not supports:
        # Root axiom/observation with no declared premise support rows.
        return True, []

    bad_cals = _revoked_calibrations(db)
    valid_ids = []
    reasons = []
    for sup in supports:
        if sup["status"] != "ACTIVE":
            reasons.append(f"support_{sup['status'].lower()}:{sup['support_id']}")
            continue
        shared = set(sup.get("shared_calibration_refs") or [])
        hit_cals = sorted(shared & bad_cals)
        if hit_cals:
            reasons.append(f"calibration_invalidated:{sup['support_id']}:{','.join(hit_cals)}")
            continue
        ok = True
        for pref in sup.get("premise_refs") or []:
            pid, prev = _parse_premise_ref(pref)
            pclaim = get_claim(db, pid, prev)
            if pclaim is None:
                continue  # External/non-claim reference token
            if pclaim["validity_status"] in ("RETRACTED", "CONTESTED"):
                reasons.append(f"premise_{pclaim['validity_status'].lower()}:{pid}@{pclaim['revision']}")
                ok = False
                break
            open_crit = db.execute(
                """SELECT count(*) FROM claim_challenges
                   WHERE claim_id=? AND claim_revision=? AND severity='CRITICAL' AND status='OPEN'""",
                (pid, pclaim["revision"]),
            ).fetchone()[0]
            if open_crit > 0:
                reasons.append(f"premise_challenged:{pid}@{pclaim['revision']}")
                ok = False
                break
            sub_ok, sub_reasons = has_valid_support_path(db, pid, pclaim["revision"], _visited=visited)
            if not sub_ok:
                reasons.extend(sub_reasons)
                ok = False
                break
        if ok:
            valid_ids.append(sup["support_id"])
    return bool(valid_ids), (valid_ids if valid_ids else reasons)


def check_claim_usable(
    db: sqlite3.Connection, claim_id: str, revision: int | None = None
) -> tuple[bool, list[str]]:
    """Authoritative synchronous usability guard (never trusts stale async projections — V04/V05)."""
    claim = get_claim(db, claim_id, revision)
    if claim is None:
        return False, [f"missing_claim:{claim_id}"]
    reasons = []
    if claim["validity_status"] != "VALID":
        reasons.append(f"validity_{claim['validity_status'].lower()}:{claim_id}@{claim['revision']}")
    open_crit = [
        r[0]
        for r in db.execute(
            """SELECT challenge_id FROM claim_challenges
               WHERE claim_id=? AND claim_revision=? AND severity='CRITICAL' AND status='OPEN'
               ORDER BY challenge_id""",
            (claim_id, claim["revision"]),
        )
    ]
    if open_crit:
        reasons.append(f"open_critical_challenges:{','.join(open_crit)}")
    sup_ok, sup_info = has_valid_support_path(db, claim_id, claim["revision"])
    if not sup_ok:
        reasons.extend(sup_info)
    return (not reasons), reasons


def _affected_scopes_for_claim(db: sqlite3.Connection, claim_id: str) -> set[str]:
    scopes = {GLOBAL_SCOPE_ID}
    for row in db.execute(
        """SELECT DISTINCT scope_id FROM context_citations
           WHERE (evidence_ref=? OR evidence_ref LIKE ?) AND scope_id IS NOT NULL""",
        (claim_id, f"{claim_id}@%"),
    ):
        scopes.add(row[0])
    # Also notify scopes whose tasks own branches referencing this card
    for row in db.execute(
        """SELECT DISTINCT t.owner_scope_id FROM tasks t
           JOIN branch_cards bc ON bc.branch_id = t.branch_id
           WHERE bc.card_id=?""",
        (claim_id,),
    ):
        scopes.add(row[0])
    return scopes


def _downstream_claims(db: sqlite3.Connection, claim_id: str) -> list[tuple[str, int]]:
    hits = set()
    rows = db.execute("SELECT claim_id, claim_revision, premise_refs_json FROM claim_supports")
    for row in rows:
        premises = json.loads(row["premise_refs_json"] or "[]")
        if any(_parse_premise_ref(p)[0] == claim_id for p in premises):
            hits.add((row["claim_id"], int(row["claim_revision"])))
    return sorted(hits)


def open_challenge(
    db: sqlite3.Connection,
    claim_id: str,
    revision: int,
    challenger_ref: str,
    quantifier_target: str,
    witness: dict | None = None,
    severity: str = "CRITICAL",
    *,
    challenge_id: str | None = None,
) -> dict:
    """Open a unique challenge and immediately apply guard_applied_at on CRITICAL (§13.1, §14.3, V04)."""
    from .delivery import enqueue_inbox

    claim = get_claim(db, claim_id, revision)
    if claim is None:
        raise ValueError(f"Unknown claim revision: {claim_id}@{revision}")
    cid = challenge_id or f"CHG-{uuid4().hex[:10]}"
    now = utcnow()
    guard_at = now if severity == "CRITICAL" else None
    db.execute(
        """INSERT INTO claim_challenges(
            challenge_id, claim_id, claim_revision, challenger_ref, quantifier_target,
            witness_json, severity, status, guard_applied_at, created_at, updated_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?)""",
        (
            cid,
            claim_id,
            int(revision),
            challenger_ref,
            quantifier_target,
            json.dumps(witness or {}, ensure_ascii=False),
            severity,
            guard_at,
            now,
            now,
        ),
    )
    if severity == "CRITICAL":
        db.execute(
            """UPDATE claim_revisions
               SET validity_status=CASE WHEN validity_status='RETRACTED' THEN 'RETRACTED' ELSE 'CONTESTED' END,
                   validity_epoch=validity_epoch+1, updated_at=?
               WHERE claim_id=? AND revision=?""",
            (now, claim_id, int(revision)),
        )
    seq = emit(
        db,
        "CLAIM_CHALLENGED",
        {
            "challenge_id": cid,
            "claim_id": claim_id,
            "revision": int(revision),
            "severity": severity,
            "quantifier_target": quantifier_target,
            "guard_applied_at": guard_at,
        },
    )
    for scope_id in _affected_scopes_for_claim(db, claim_id):
        if db.execute("SELECT 1 FROM scopes WHERE scope_id=?", (scope_id,)).fetchone():
            enqueue_inbox(
                db,
                scope_id,
                seq,
                "PREMISE_CHALLENGED",
                "CRITICAL" if severity == "CRITICAL" else "HIGH",
                {
                    "challenge_id": cid,
                    "claim_id": claim_id,
                    "revision": int(revision),
                    "severity": severity,
                    "quantifier_target": quantifier_target,
                },
                guard_applied_at=guard_at,
            )
    row = db.execute("SELECT * FROM claim_challenges WHERE challenge_id=?", (cid,)).fetchone()
    return decode_row(row)


def resolve_challenge(
    db: sqlite3.Connection,
    challenge_id: str,
    resolution: str,
    verdict_id: str,
    *,
    narrowed_scope: list[str] | tuple[str, ...] | None = None,
    narrowed_statement: str | None = None,
) -> dict:
    """Resolve ONLY the specified challenge_id; never clear unrelated OPEN CRITICAL challenges (V04)."""
    if resolution not in ("RESOLVED_DISMISSED", "RESOLVED_NARROWED", "RESOLVED_RETRACTED"):
        raise ValueError(f"Invalid challenge resolution: {resolution}")
    row = db.execute("SELECT * FROM claim_challenges WHERE challenge_id=?", (challenge_id,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown challenge: {challenge_id}")
    chg = decode_row(row)
    claim_id, revision = chg["claim_id"], int(chg["claim_revision"])
    now = utcnow()
    db.execute(
        """UPDATE claim_challenges
           SET status=?, resolved_by_verdict_id=?, updated_at=?
           WHERE challenge_id=?""",
        (resolution, verdict_id, now, challenge_id),
    )

    remaining_open = db.execute(
        """SELECT count(*) FROM claim_challenges
           WHERE claim_id=? AND claim_revision=? AND severity='CRITICAL' AND status='OPEN'""",
        (claim_id, revision),
    ).fetchone()[0]

    new_revision = None
    retraction_result = None
    if resolution == "RESOLVED_RETRACTED":
        retraction_result = retract_premise(db, f"{claim_id}@{revision}", reason=f"challenge:{challenge_id}")
    elif resolution == "RESOLVED_NARROWED":
        old = get_claim(db, claim_id, revision)
        next_rev = (_latest_revision(db, claim_id) or revision) + 1
        new_conds = list(narrowed_scope) if narrowed_scope is not None else list(old["scope_conditions"])
        new_claim = register_claim(
            db,
            claim_id,
            old["card_id"],
            narrowed_statement or old["statement"],
            revision=next_rev,
            claim_type=old["claim_type"],
            scope_conditions=new_conds,
            evidence_bundle=old["evidence_bundle"],
            verification_rule_version=old["verification_rule_version"],
            validity_status="VALID" if remaining_open == 0 else "CONTESTED",
            task_namespace=old["task_namespace"],
        )
        # Preserve original revision as NARROWED pointing to its successor.
        db.execute(
            """UPDATE claim_revisions
               SET validity_status='NARROWED', superseded_by_revision=?,
                   validity_epoch=validity_epoch+1, updated_at=?
               WHERE claim_id=? AND revision=?""",
            (next_rev, now, claim_id, revision),
        )
        new_revision = new_claim["revision"]
    elif resolution == "RESOLVED_DISMISSED" and remaining_open == 0:
        sup_ok, _ = has_valid_support_path(db, claim_id, revision)
        if sup_ok:
            db.execute(
                """UPDATE claim_revisions
                   SET validity_status='VALID', validity_epoch=validity_epoch+1, updated_at=?
                   WHERE claim_id=? AND revision=? AND validity_status='CONTESTED'""",
                (now, claim_id, revision),
            )

    usable, reasons = check_claim_usable(db, claim_id, revision)
    emit(
        db,
        "CHALLENGE_RESOLVED",
        {
            "challenge_id": challenge_id,
            "claim_id": claim_id,
            "revision": revision,
            "resolution": resolution,
            "verdict_id": verdict_id,
            "remaining_open_critical": remaining_open,
            "usable": usable,
            "new_revision": new_revision,
        },
    )
    return {
        "challenge_id": challenge_id,
        "claim_id": claim_id,
        "revision": revision,
        "resolution": resolution,
        "remaining_open_critical": remaining_open,
        "usable": usable,
        "reasons": reasons,
        "new_revision": new_revision,
        "retraction": retraction_result,
    }


def taint_affected_contexts(
    db: sqlite3.Connection, invalidated_refs: list[str] | set[str]
) -> dict:
    """Mark context citations and revoke CLI session bindings using retracted premises (V06)."""
    if not invalidated_refs:
        return {"revoked_branches": [], "advisory_branches": []}
    ref_bases = {_parse_premise_ref(r)[0] for r in invalidated_refs}
    now = utcnow()
    revoked_branches: set[str] = set()
    advisory_branches: set[str] = set()

    rows = [
        decode_row(r)
        for r in db.execute(
            "SELECT * FROM context_citations WHERE use_kind IN ('USED_AS_BASIS', 'PROVIDED')"
        )
    ]
    for row in rows:
        base_ref = _parse_premise_ref(row["evidence_ref"])[0]
        if base_ref not in ref_bases and row["evidence_ref"] not in invalidated_refs:
            continue
        db.execute("UPDATE context_citations SET tainted=1 WHERE id=?", (row["id"],))
        bid = row.get("branch_id")
        if not bid:
            continue
        if row["use_kind"] == "USED_AS_BASIS":
            revoked_branches.add(bid)
        else:
            advisory_branches.add(bid)

    for bid in sorted(revoked_branches):
        # Revoke active native session binding while keeping audit history.
        saved = get_checkpoint(db, "native_session:" + bid)
        if saved:
            archive = get_checkpoint(db, "revoked_sessions:" + bid, [])
            archive.append({**saved, "revoked_at": now, "reason_refs": sorted(ref_bases)})
            checkpoint(db, "revoked_sessions:" + bid, archive)
            db.execute("DELETE FROM checkpoints WHERE key=?", ("native_session:" + bid,))
        last_report = get_checkpoint(db, "last_report:" + bid)
        if isinstance(last_report, dict):
            last_report["tainted"] = True
            last_report["tainted_by"] = sorted(ref_bases)
            checkpoint(db, "last_report:" + bid, last_report)
        emit(
            db,
            "SESSION_REVOKED_ON_RETRACTION",
            {"branch_id": bid, "invalidated_refs": sorted(ref_bases)},
            bid,
        )

    return {
        "revoked_branches": sorted(revoked_branches),
        "advisory_branches": sorted(advisory_branches - revoked_branches),
    }


def retract_premise(db: sqlite3.Connection, premise_ref: str, reason: str = "") -> dict:
    """Retract a premise and propagate along claim_supports without harming independent OR paths (V05)."""
    from .delivery import enqueue_inbox

    root_id, root_rev = _parse_premise_ref(premise_ref)
    if root_rev is None:
        root_rev = _latest_revision(db, root_id)
    now = utcnow()
    invalidated_refs: set[str] = {root_id}
    if root_rev is not None:
        invalidated_refs.add(f"{root_id}@{root_rev}")
        db.execute(
            """UPDATE claim_revisions
               SET validity_status='RETRACTED', validity_epoch=validity_epoch+1, updated_at=?
               WHERE claim_id=? AND revision=?""",
            (now, root_id, int(root_rev)),
        )
    seq = emit(
        db,
        "CLAIM_RETRACTED",
        {"premise_ref": premise_ref, "reason": reason},
    )

    queue = [root_id]
    affected_claims = []
    preserved_claims = []
    seen_targets = set()

    while queue:
        current = queue.pop(0)
        for cid, crev in _downstream_claims(db, current):
            # Mark ONLY support paths referencing `current` as INVALIDATED.
            for sup_row in db.execute(
                "SELECT support_id, premise_refs_json, status FROM claim_supports WHERE claim_id=? AND claim_revision=?",
                (cid, crev),
            ):
                premises = json.loads(sup_row["premise_refs_json"] or "[]")
                if any(_parse_premise_ref(p)[0] == current for p in premises):
                    db.execute(
                        "UPDATE claim_supports SET status='INVALIDATED', updated_at=? WHERE support_id=?",
                        (now, sup_row["support_id"]),
                    )
            key = (cid, crev)
            if key in seen_targets:
                continue
            seen_targets.add(key)
            still_valid, info = has_valid_support_path(db, cid, crev)
            if still_valid:
                preserved_claims.append({"claim_id": cid, "revision": crev, "surviving_supports": info})
            else:
                db.execute(
                    """UPDATE claim_revisions
                       SET validity_status='CONTESTED', validity_epoch=validity_epoch+1, updated_at=?
                       WHERE claim_id=? AND revision=? AND validity_status='VALID'""",
                    (now, cid, crev),
                )
                affected_claims.append({"claim_id": cid, "revision": crev, "reasons": info})
                invalidated_refs.add(cid)
                invalidated_refs.add(f"{cid}@{crev}")
                queue.append(cid)
                for scope_id in _affected_scopes_for_claim(db, cid):
                    if db.execute("SELECT 1 FROM scopes WHERE scope_id=?", (scope_id,)).fetchone():
                        enqueue_inbox(
                            db,
                            scope_id,
                            seq,
                            "PREMISE_CHALLENGED",
                            "CRITICAL",
                            {"claim_id": cid, "revision": crev, "retracted_premise": current, "reason": reason},
                            guard_applied_at=now,
                        )

    taint_info = taint_affected_contexts(db, invalidated_refs)
    return {
        "retracted": premise_ref,
        "affected_claims": affected_claims,
        "preserved_claims": preserved_claims,
        "taint": taint_info,
    }


def invalidate_calibration(db: sqlite3.Connection, calibration_ref: str, reason: str = "") -> dict:
    """Invalidate a shared calibration reference across ALL support paths referencing it (V05)."""
    from .delivery import enqueue_inbox

    now = utcnow()
    bad_cals = _revoked_calibrations(db)
    bad_cals.add(calibration_ref)
    checkpoint(db, "invalidated_calibrations", sorted(bad_cals))

    seq = emit(
        db,
        "CALIBRATION_INVALIDATED",
        {"calibration_ref": calibration_ref, "reason": reason},
    )
    impacted_pairs: set[tuple[str, int]] = set()
    invalidated_supports = []
    for row in db.execute("SELECT * FROM claim_supports"):
        sup = decode_row(row)
        if calibration_ref in (sup.get("shared_calibration_refs") or []):
            db.execute(
                "UPDATE claim_supports SET status='PENDING_RECHECK', updated_at=? WHERE support_id=?",
                (now, sup["support_id"]),
            )
            invalidated_supports.append(sup["support_id"])
            impacted_pairs.add((sup["claim_id"], int(sup["claim_revision"])))

    affected_claims = []
    preserved_claims = []
    invalidated_refs: set[str] = {calibration_ref}
    for cid, crev in sorted(impacted_pairs):
        still_valid, info = has_valid_support_path(db, cid, crev)
        if still_valid:
            preserved_claims.append({"claim_id": cid, "revision": crev, "surviving_supports": info})
        else:
            db.execute(
                """UPDATE claim_revisions
                   SET validity_status='CONTESTED', validity_epoch=validity_epoch+1, updated_at=?
                   WHERE claim_id=? AND revision=? AND validity_status='VALID'""",
                (now, cid, crev),
            )
            affected_claims.append({"claim_id": cid, "revision": crev, "reasons": info})
            invalidated_refs.add(cid)
            invalidated_refs.add(f"{cid}@{crev}")
            for scope_id in _affected_scopes_for_claim(db, cid):
                if db.execute("SELECT 1 FROM scopes WHERE scope_id=?", (scope_id,)).fetchone():
                    enqueue_inbox(
                        db,
                        scope_id,
                        seq,
                        "PREMISE_CHALLENGED",
                        "CRITICAL",
                        {
                            "claim_id": cid,
                            "revision": crev,
                            "invalidated_calibration": calibration_ref,
                            "reason": reason,
                        },
                        guard_applied_at=now,
                    )

    taint_info = taint_affected_contexts(db, invalidated_refs)
    return {
        "calibration_ref": calibration_ref,
        "invalidated_supports": invalidated_supports,
        "affected_claims": affected_claims,
        "preserved_claims": preserved_claims,
        "taint": taint_info,
    }


def record_context_citations(
    db: sqlite3.Connection,
    context_id: str,
    citations: list[dict],
    *,
    session_id: str | None = None,
    branch_id: str | None = None,
    scope_id: str | None = None,
) -> None:
    now = utcnow()
    for cite in citations:
        use_kind = cite.get("use_kind", "PROVIDED")
        if use_kind not in ("PROVIDED", "USED_AS_BASIS", "HISTORICAL_CHALLENGE"):
            raise ValueError(f"Unsupported use_kind: {use_kind}")
        db.execute(
            """INSERT INTO context_citations(
                context_id, session_id, branch_id, scope_id,
                evidence_ref, evidence_revision, use_kind, tainted, created_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (
                context_id,
                session_id,
                branch_id,
                scope_id,
                str(cite["evidence_ref"]),
                cite.get("evidence_revision"),
                use_kind,
                now,
            ),
        )


def assemble_context(
    db: sqlite3.Connection,
    root: Path,
    branch: dict,
    scope_id: str | None,
    *,
    max_chars: int = 24000,
    directed_wants: bool = True,
) -> dict:
    """Priority-tiered context assembly excluding retracted premises and tainted summaries (§14.1, V06)."""
    bid = branch["id"]
    revoked_flag = bool(get_checkpoint(db, "revoked_sessions:" + bid))
    last_report_meta = get_checkpoint(db, "last_report:" + bid)
    report_tainted = isinstance(last_report_meta, dict) and bool(last_report_meta.get("tainted"))

    # Separate usable premises from retracted/contested notices.
    usable_premises = []
    retracted_notices = []
    rows = [
        decode_row(r)
        for r in db.execute(
            """WITH RECURSIVE required(id) AS (
                   SELECT card_id FROM branch_cards WHERE branch_id=?
                   UNION
                   SELECT d.depends_on_id FROM card_dependencies d JOIN required r ON d.card_id=r.id
               )
               SELECT c.* FROM blackboard_cards c JOIN required r ON c.id=r.id ORDER BY c.id""",
            (bid,),
        )
    ]
    for card in rows:
        claim = get_claim(db, card["id"])
        if claim is not None:
            ok, reasons = check_claim_usable(db, claim["claim_id"], claim["revision"])
            if not ok:
                retracted_notices.append(
                    {
                        "claim_id": claim["claim_id"],
                        "revision": claim["revision"],
                        "validity_status": claim["validity_status"],
                        "reasons": reasons,
                    }
                )
                continue
        card.pop("verification_evidence", None)
        usable_premises.append(card)

    # Also include retracted claims that tainted this branch's citations.
    tainted_refs = {
        r[0]
        for r in db.execute(
            "SELECT DISTINCT evidence_ref FROM context_citations WHERE branch_id=? AND tainted=1",
            (bid,),
        )
    }
    for ref in sorted(tainted_refs):
        if not any(n["claim_id"] == _parse_premise_ref(ref)[0] for n in retracted_notices):
            retracted_notices.append(
                {"claim_id": _parse_premise_ref(ref)[0], "validity_status": "TAINTED", "reasons": ["cited_before_retraction"]}
            )

    # Directed wants vs legacy global 12-want injection.
    if directed_wants:
        wants = [
            decode_row(r)
            for r in db.execute(
                """SELECT * FROM want_items
                   WHERE status='OPEN' AND (requester_branch_id=? OR requester_branch_id IN (
                       SELECT branch_id FROM tasks WHERE owner_scope_id=? AND branch_id IS NOT NULL
                   ))
                   ORDER BY updated_at DESC LIMIT 8""",
                (bid, scope_id or GLOBAL_SCOPE_ID),
            )
        ]
    else:
        wants = [
            decode_row(r)
            for r in db.execute(
                "SELECT * FROM want_items WHERE status='OPEN' ORDER BY updated_at DESC LIMIT 12"
            )
        ]

    # Critical challenges relevant to this scope/branch.
    challenges = [
        decode_row(r)
        for r in db.execute(
            "SELECT * FROM claim_challenges WHERE status='OPEN' AND severity='CRITICAL' ORDER BY created_at DESC LIMIT 8"
        )
    ]

    # Clean summary rebuild if session/last_report was tainted by retraction.
    omitted_ids: list[dict] = []
    optional_failures = [
        decode_row(r)
        for r in db.execute(
            "SELECT id, category, problem_norm, stop_condition, reopen_when_json FROM failure_records WHERE scope_id=? ORDER BY created_at DESC LIMIT 6",
            (scope_id or GLOBAL_SCOPE_ID,),
        )
    ]
    if report_tainted or revoked_flag:
        omitted_ids.append({"id": f"last_report:{bid}", "reason": "tainted_by_retracted_premise"})

    # Budget optional material without ever dropping required premises or retracted_notices.
    required_payload = {
        "usable_premises": usable_premises,
        "retracted_notices": retracted_notices,
        "critical_challenges": challenges,
        "open_wants": wants,
        "rebuilt_clean_context": bool(report_tainted or revoked_flag),
    }
    used = len(json.dumps(required_payload, ensure_ascii=False))
    included_failures = []
    for rec in optional_failures:
        size = len(json.dumps(rec, ensure_ascii=False))
        if used + size <= max_chars:
            included_failures.append(rec)
            used += size
        else:
            omitted_ids.append({"id": rec["id"], "reason": "context_budget_exceeded"})

    return {
        **required_payload,
        "failure_memory": included_failures,
        "omitted_ids": omitted_ids,
        "tainted_session_revoked": revoked_flag,
    }


def recall(
    db: sqlite3.Connection,
    root: Path,
    caller_scope_id: str,
    caller_branch_id: str | None,
    ref: str,
    purpose: str = "",
    max_bytes: int = 8000,
) -> dict:
    """Permission-checked on-demand evidence lookup (§14.1)."""
    # Refuse direct access to another branch's private draft/notes unless global/same scope.
    if ref.startswith("capsule://branches/"):
        parts = ref.removeprefix("capsule://branches/").split("/")
        target_bid = parts[0] if parts else ""
        if (
            caller_scope_id != GLOBAL_SCOPE_ID
            and target_bid != caller_branch_id
            and len(parts) > 1
            and parts[1] in ("draft", "notes.md")
        ):
            row = db.execute(
                "SELECT owner_scope_id FROM tasks WHERE branch_id=? LIMIT 1", (target_bid,)
            ).fetchone()
            if not row or row[0] != caller_scope_id:
                raise PermissionError(
                    f"Scope {caller_scope_id} is not authorized to read private L0 material of {target_bid}"
                )
        path = resolve_uri(root, ref)
        if not path.is_file():
            return {"ref": ref, "found": False, "content": ""}
        data = path.read_bytes()[:max_bytes]
        return {
            "ref": ref,
            "found": True,
            "purpose": purpose,
            "content": data.decode("utf8", errors="replace"),
            "truncated": path.stat().st_size > max_bytes,
        }

    # Check claim revision store.
    cid, rev = _parse_premise_ref(ref)
    if claim := get_claim(db, cid, rev):
        usable, reasons = check_claim_usable(db, claim["claim_id"], claim["revision"])
        return {
            "ref": f"{claim['claim_id']}@{claim['revision']}",
            "found": True,
            "purpose": purpose,
            "validity_status": claim["validity_status"],
            "usable": usable,
            "reasons": reasons,
            "content": claim["statement"][:max_bytes],
        }

    # Check blackboard card.
    row = db.execute("SELECT * FROM blackboard_cards WHERE id=?", (ref,)).fetchone()
    if row:
        card = decode_row(row)
        return {
            "ref": ref,
            "found": True,
            "purpose": purpose,
            "tier": card["tier"],
            "content": card["statement"][:max_bytes],
        }
    return {"ref": ref, "found": False, "content": ""}


# ---------------------------------------------------------------------------
# Shared Tree-Wide Evaluation Access History (§17.1, V10)
# ---------------------------------------------------------------------------


def register_eval_dataset(
    db: sqlite3.Connection,
    dataset_id: str,
    source_fingerprint: str,
    role: str,
    *,
    sampling_unit: str = "sample",
    calibration_ref: str = "",
    split_version: str = "v1",
    isolation_verified: bool = True,
    aliases: list[str] | tuple[str, ...] = (),
) -> dict:
    if role not in ("EXPLORATION", "VALIDATION", "BLIND_FINAL"):
        raise ValueError(f"Unsupported eval dataset role: {role}")
    now = utcnow()
    db.execute(
        """INSERT INTO eval_datasets(
            dataset_id, source_fingerprint, role, sampling_unit, calibration_ref,
            split_version, isolation_verified, aliases_json, created_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(dataset_id) DO UPDATE SET
            aliases_json=excluded.aliases_json,
            isolation_verified=excluded.isolation_verified""",
        (
            dataset_id,
            source_fingerprint,
            role,
            sampling_unit,
            calibration_ref,
            split_version,
            int(bool(isolation_verified)),
            json.dumps(list(dict.fromkeys(aliases)), ensure_ascii=False),
            now,
        ),
    )
    row = db.execute("SELECT * FROM eval_datasets WHERE dataset_id=?", (dataset_id,)).fetchone()
    return decode_row(row)


def _branch_ancestors(
    db: sqlite3.Connection, branch_id: str | None, extra: list[str] | tuple[str, ...] = ()
) -> set[str]:
    ancestors = set(extra)
    stack = [branch_id] if branch_id else []
    while stack:
        current = stack.pop()
        if not current or current in ancestors:
            continue
        ancestors.add(current)
        row = db.execute(
            "SELECT parent_id, merged_from_json FROM branches WHERE id=?", (current,)
        ).fetchone()
        if row:
            if row["parent_id"]:
                stack.append(row["parent_id"])
            stack.extend(json.loads(row["merged_from_json"] or "[]"))
    return ancestors


def record_eval_access(
    db: sqlite3.Connection,
    dataset_id: str,
    branch_id: str | None,
    access_kind: str,
    *,
    candidate_ref: str = "",
    feedback_summary: str = "",
    scope_id: str | None = None,
    task_id: str | None = None,
    attempt_id: str | None = None,
    derived_from_branches: list[str] | tuple[str, ...] = (),
) -> dict:
    """Record access keyed by source_fingerprint so renaming/branching cannot hide contamination (V10)."""
    if access_kind not in ("READ", "FEEDBACK", "BLIND_VERDICT"):
        raise ValueError(f"Unsupported access_kind: {access_kind}")
    ds_row = db.execute("SELECT * FROM eval_datasets WHERE dataset_id=?", (dataset_id,)).fetchone()
    if ds_row is None:
        raise ValueError(f"Unknown eval dataset: {dataset_id}")
    ds = decode_row(ds_row)
    fp = ds["source_fingerprint"]

    ancestors = _branch_ancestors(db, branch_id, derived_from_branches)
    prior_rows = [
        decode_row(r)
        for r in db.execute(
            "SELECT * FROM eval_access_log WHERE source_fingerprint=? ORDER BY id", (fp,)
        )
    ]
    contaminated_by = []
    for prior in prior_rows:
        # Any prior feedback on the same fingerprint contaminates subsequent blind claims
        # when the branch lineage overlaps or a blind-final set was already exposed.
        if prior["branch_id"] in ancestors or (
            prior["access_kind"] in ("FEEDBACK", "BLIND_VERDICT")
            and ds["role"] == "BLIND_FINAL"
            and access_kind == "BLIND_VERDICT"
        ):
            contaminated_by.append(
                {
                    "access_id": prior["id"],
                    "dataset_id": prior["dataset_id"],
                    "branch_id": prior["branch_id"],
                    "access_kind": prior["access_kind"],
                }
            )
    independent = bool(ds["isolation_verified"]) and not contaminated_by
    now = utcnow()
    log_id = db.execute(
        """INSERT INTO eval_access_log(
            dataset_id, source_fingerprint, branch_id, scope_id, task_id, attempt_id,
            access_kind, candidate_ref, feedback_summary, contaminated_by_json,
            independence_verified, created_at
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            dataset_id,
            fp,
            branch_id,
            scope_id,
            task_id,
            attempt_id,
            access_kind,
            candidate_ref,
            feedback_summary,
            json.dumps(contaminated_by, ensure_ascii=False),
            int(independent),
            now,
        ),
    ).lastrowid
    emit(
        db,
        "EVAL_ACCESS_RECORDED",
        {
            "log_id": log_id,
            "dataset_id": dataset_id,
            "source_fingerprint": fp,
            "branch_id": branch_id,
            "access_kind": access_kind,
            "independence_verified": independent,
            "contaminated_count": len(contaminated_by),
        },
        branch_id,
    )
    row = db.execute("SELECT * FROM eval_access_log WHERE id=?", (log_id,)).fetchone()
    return decode_row(row)
