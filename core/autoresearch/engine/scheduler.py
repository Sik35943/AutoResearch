"""Read-only decisions over a capsule checkpoint."""

import math
import re
from sqlite3 import Connection

from ..models.blackboard import BlackboardCard, WantItem
from ..models.tree import EpistemicMove
from ..models.verdicts import AxiomInitOutput, BranchProposal
from ..storage.blackboard_fs import search_cards
from ..storage.db import decode_row


def resolve_lineage(db: Connection, proposal: BranchProposal, parent: str | None) -> BranchProposal:
    """Use the same real sources for validation, scheduling and the rendered tree."""
    if parent and not db.execute("SELECT 1 FROM branches WHERE id=?", (parent,)).fetchone():
        raise ValueError(f"Unknown parent branch: {parent}")
    sources = list(dict.fromkeys(proposal.merged_from))
    for source in sources:
        if not db.execute("SELECT 1 FROM branches WHERE id=?", (source,)).fetchone():
            raise ValueError(f"Unknown synthesis parent: {source}")
    if proposal.epistemic_move != EpistemicMove.SYNTHESIS:
        return proposal
    # Child proposals have an implicit tree parent, even when merged_from omits it.
    if len(sources) < 2:
        if not parent:
            raise ValueError(
                "A synthesis without a tree parent needs two distinct existing branch IDs"
            )
        if not sources or sources == [parent]:
            return proposal.model_copy(
                update={"epistemic_move": EpistemicMove.DEEP_DERIVATION, "merged_from": []}
            )
        sources.insert(0, parent)
    return proposal.model_copy(update={"merged_from": sources})


def validate_lineage(db: Connection, answer, branch_id: str | None) -> None:
    """Check references before caching. The original proposal is retained for the commit log."""
    for proposal in getattr(answer, "branches", []):
        if isinstance(answer, AxiomInitOutput) and proposal.merged_from:
            raise ValueError("Initial branches cannot cite synthesis parents")
        resolve_lineage(db, proposal, getattr(proposal, "parent_id", None))
    for proposal in getattr(answer, "child_branches", []):
        resolve_lineage(db, proposal, branch_id)


def select_branch(db: Connection) -> dict | None:
    """Keep the best UCB arm per niche, then compare those elites.

    Count past visits even when an arm has since closed. A new child in a
    heavily explored niche should not reset that niche's exploration budget.
    """
    visits = dict(db.execute("SELECT niche_tag, sum(ucb_visits) FROM branches GROUP BY niche_tag"))
    log_n = math.log1p(sum(visits.values()))
    active = {row[0] for row in db.execute("SELECT niche_tag FROM branches WHERE status='ACTIVE'")}
    elites = {}
    for row in db.execute("SELECT * FROM branches WHERE status='PENDING' ORDER BY created_at,id"):
        tag = row["niche_tag"]
        exploration = math.sqrt(2 * log_n / (1 + row["ucb_visits"]))
        diversity = math.sqrt(log_n / (1 + visits[tag]))
        # A bounded prior lets the Director boost a branch without starving its peers.
        prior = math.tanh(row["priority_score"] - 0.5)
        score = row["ucb_value"] + exploration + diversity + prior - (tag in active)
        if tag not in elites or score > elites[tag][0]:
            elites[tag] = score, row
    if not elites:
        return None
    return decode_row(max(elites.values(), key=lambda pair: pair[0])[1])


def _normalize(text: str) -> str:
    return " ".join(text.casefold().split()).strip(" .?!。？！")


def _mentions(text: str, phrase: str) -> bool:
    if not phrase:
        return False
    if re.search(r"[\u3400-\u9fff]", phrase):
        return phrase in text
    return bool(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text))


def match_wants(db: Connection) -> list[tuple[WantItem, BlackboardCard]]:
    """Match a stated gap or every explicit keyword, never incidental FTS hits.

    The caller commits the satisfaction and wake-up together. A crash before
    that commit leaves the pair eligible on the next pass.
    """
    matches = []
    for row in db.execute(
        "SELECT * FROM want_items WHERE status='OPEN' AND satisfied_by_card_id IS NULL ORDER BY id"
    ):
        want = WantItem.model_validate(decode_row(row))
        gap = _normalize(want.formal_gap)
        keywords = {_normalize(word) for word in want.keywords} - {""}
        # A concurrent producer may have published after the requester's
        # context snapshot but before the request itself was committed.
        started = db.execute(
            """SELECT MAX(timestamp) FROM events
            WHERE event_type='STEP_STARTED' AND branch_id=? AND timestamp<=?""",
            (want.requester_branch_id, want.created_at),
        ).fetchone()[0]
        for entry in db.execute(
            """SELECT * FROM blackboard_cards
               WHERE tier='L2' AND verification_status='CRITIC_APPROVED' AND created_at >= ?
               ORDER BY created_at DESC, id DESC""",
            (started or want.created_at,),
        ):
            text = _normalize(entry["title"]) + "\n" + _normalize(entry["statement"])
            if _mentions(text, gap) or (keywords and all(_mentions(text, k) for k in keywords)):
                matches.append((want, BlackboardCard.model_validate(decode_row(entry))))
                break
    return matches


def relevant_cards(db: Connection, branch: dict, top_k: int = 6) -> list[dict]:
    """Return mandatory dependencies first, then ranked hits without duplicate cards or logs."""
    rows = db.execute(
        """WITH RECURSIVE required(id) AS (
               SELECT card_id FROM branch_cards WHERE branch_id=?
               UNION
               SELECT d.depends_on_id FROM card_dependencies d JOIN required r ON d.card_id=r.id
           )
           SELECT c.* FROM blackboard_cards c JOIN required r ON c.id=r.id ORDER BY c.id""",
        (branch["id"],),
    )
    cards = {row["id"]: decode_row(row) for row in rows}
    query = " ".join(branch[key] for key in ("title", "hypothesis", "niche_tag"))
    for hit in search_cards(db, query, top_k):
        cards.setdefault(hit["id"], hit)
    for card in cards.values():
        card.pop("verification_evidence", None)
    return list(cards.values())


def director_digest(db: Connection) -> dict:
    """Bound the review context independently of the capsule's age and log volume."""

    def rows(sql, params=()):
        return [decode_row(row) for row in db.execute(sql, params)]

    cards = []
    for tier in ("L2", "L_NEG"):
        cards.extend(
            rows(
                """SELECT id, tier, source_branch_id, substr(title,1,160) AS title,
                      substr(statement,1,400) AS statement, substr(scope_boundary,1,160) AS scope_boundary
               FROM blackboard_cards WHERE tier=? ORDER BY updated_at DESC, id LIMIT 16""",
                (tier,),
            )
        )
    ids = [card["id"] for card in cards]
    return {
        "cards": cards,
        "dependencies": rows(
            f"SELECT * FROM card_dependencies WHERE card_id IN ({','.join('?' for _ in ids)}) "
            "ORDER BY card_id, depends_on_id LIMIT 96",
            ids,
        )
        if ids
        else [],
        "wants": rows(
            """SELECT id, requester_branch_id, substr(title,1,160) AS title,
                      substr(formal_gap,1,320) AS formal_gap
               FROM want_items WHERE status='OPEN' ORDER BY updated_at DESC, id LIMIT 24"""
        ),
        "branches": rows(
            """SELECT id, parent_id, merged_from_json, status, epistemic_move, niche_tag,
                      ucb_visits, ucb_value, priority_score, substr(title,1,160) AS title,
                      substr(summary,1,240) AS summary
               FROM branches ORDER BY status='PENDING' DESC, updated_at DESC, id LIMIT 48"""
        ),
    }
