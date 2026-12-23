"""SQLite owns promotions. Editable Markdown is imported only below L2."""

import hashlib
import re
from graphlib import TopologicalSorter
from pathlib import Path
from sqlite3 import Connection

import yaml

from ..models.blackboard import BlackboardCard, DependencyEdge, WantItem
from .capsule import resolve_uri
from .db import decode_row, encode_row, stage_write, utcnow


def _markdown(item, dependencies=()):
    data = item.model_dump(mode="json")
    if isinstance(item, BlackboardCard):
        body = data.pop("statement")
        data["dependencies"] = [e.model_dump(mode="json") for e in dependencies]
    else:
        body = data.pop("formal_gap")
    header = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    return f"---\n{header}---\n{body}\n".encode()


def _upsert(db, table, item):
    values = encode_row(item.model_dump(mode="json"))
    updates = ",".join(f"{k}=excluded.{k}" for k in values if k != "id")
    db.execute(
        f"INSERT INTO {table} ({','.join(values)}) VALUES ({','.join('?' * len(values))}) "
        f"ON CONFLICT(id) DO UPDATE SET {updates}",
        tuple(values.values()),
    )


def _write_card(root, db, card, dependencies):
    prior = db.execute("SELECT tier FROM blackboard_cards WHERE id=?", (card.id,)).fetchone()
    if prior and (prior[0] == "L2" or prior[0] != card.tier):
        raise ValueError("Cannot replace a verified card or change tier")
    if any(e.card_id != card.id for e in dependencies):
        raise ValueError("Dependency must belong to this card")
    path = resolve_uri(root, card.file_uri)
    _upsert(db, "blackboard_cards", card)
    db.execute("DELETE FROM card_dependencies WHERE card_id=?", (card.id,))
    db.executemany(
        "INSERT INTO card_dependencies VALUES (?,?,?)",
        [(card.id, e.depends_on_id, e.relation) for e in dependencies],
    )
    if db.execute(
        """WITH RECURSIVE ancestors(id) AS (
          SELECT depends_on_id FROM card_dependencies WHERE card_id=?
          UNION SELECT depends_on_id FROM card_dependencies JOIN ancestors ON card_id=ancestors.id
        ) SELECT 1 FROM ancestors WHERE id=?""",
        (card.id, card.id),
    ).fetchone():
        raise ValueError("Blackboard dependency cycle")
    db.execute("DELETE FROM blackboard_fts WHERE card_id=?", (card.id,))
    db.execute(
        "INSERT INTO blackboard_fts VALUES (?,?,?,?,?)",
        (card.id, card.tier, card.title, card.statement, " ".join(card.assumptions)),
    )
    stage_write(db, path, _markdown(card, dependencies))


def save_card(root: Path, db: Connection, card: BlackboardCard, dependencies=()):
    if card.tier == "L2" or card.verification_status == "CRITIC_APPROVED":
        raise ValueError("Verified cards require the promotion gate")
    _write_card(root, db, card, dependencies)


def _check_evidence(root, card):
    sandbox = card.verification_evidence.get("sandbox")
    critic = card.verification_evidence.get("critic")
    if not (
        card.tier == "L2"
        and card.verification_status == "CRITIC_APPROVED"
        and card.source_branch_id
        and card.repro_script_uri
        and card.repro_script_uri.startswith(f"capsule://branches/{card.source_branch_id}/scripts/")
        and isinstance(sandbox, dict)
        and type(sandbox.get("exit_code")) is int
        and sandbox["exit_code"] == 0
        and not sandbox.get("timed_out")
        and isinstance(critic, dict)
        and critic.get("fresh_context") is True
        and critic.get("model")
        and critic.get("verdict") == "PROMOTE_L2"
    ):
        raise ValueError("Missing sandbox or independent critic evidence")
    source = resolve_uri(root, card.repro_script_uri)
    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != sandbox.get(
        "script_sha256"
    ):
        raise ValueError("Reproduction script hash mismatch")


def promote_card(root: Path, db: Connection, card: BlackboardCard, dependencies=()):
    """Called by the engine only after sandbox and fresh critic approval."""
    from ..engine.evidence import check_claim_usable, get_claim

    _check_evidence(root, card)
    for edge in dependencies:
        if edge.relation in ("USES", "EXTENDS") and get_claim(db, edge.depends_on_id) is not None:
            usable, reasons = check_claim_usable(db, edge.depends_on_id)
            if not usable:
                raise ValueError(
                    f"Cannot promote {card.id}: premise {edge.depends_on_id} is not usable ({reasons})"
                )
    _write_card(root, db, card, dependencies)


def save_want(root: Path, db: Connection, want: WantItem):
    if (
        want.status == "SATISFIED"
        and not db.execute(
            "SELECT 1 FROM blackboard_cards WHERE id=? AND tier='L2' AND verification_status='CRITIC_APPROVED'",
            (want.satisfied_by_card_id,),
        ).fetchone()
    ):
        raise ValueError("Want requires a verified L2 card")
    _upsert(db, "want_items", want)
    stage_write(db, resolve_uri(root, want.file_uri), _markdown(want))


def search_cards(db: Connection, query: str, top_k=6) -> list[dict]:
    tokens = dict.fromkeys(re.findall(r"\w+", query)[:48])
    if not tokens or top_k <= 0:
        return []
    match = " OR ".join(f'"{word}"' for word in tokens)
    return [
        decode_row(row)
        for row in db.execute(
            """SELECT c.* FROM blackboard_fts JOIN blackboard_cards c ON c.id=blackboard_fts.card_id
           WHERE blackboard_fts MATCH ? ORDER BY rank, c.id LIMIT ?""",
            (match, top_k),
        )
    ]


def sync_board(root: Path, db: Connection):
    """Restore missing projections and import draft changes in dependency order."""
    originals = {}
    for table, cls in (("blackboard_cards", BlackboardCard), ("want_items", WantItem)):
        for row in db.execute(f"SELECT * FROM {table}"):
            item = cls.model_validate(decode_row(row))
            path = resolve_uri(root, item.file_uri)
            edges = [
                DependencyEdge(**dict(r))
                for r in db.execute(
                    "SELECT * FROM card_dependencies WHERE card_id=? ORDER BY rowid", (item.id,)
                )
            ]
            verified = isinstance(item, BlackboardCard) and item.tier == "L2"
            if verified:
                _check_evidence(root, item)
            originals[path] = _markdown(item, edges)
            if not path.exists() or (verified and path.read_bytes() != originals[path]):
                stage_write(db, path, originals[path])

    drafts = {}
    order = TopologicalSorter()
    for folder in ("L1", "L-Neg", "L2", "want_list"):
        directory = resolve_uri(root, f"capsule://blackboard/{folder}")
        for file in directory.glob("*.md"):
            path = resolve_uri(root, f"capsule://blackboard/{folder}/{file.name}")
            if folder == "L2":
                if path not in originals:
                    raise ValueError("Cannot import L2 from Markdown")
                continue
            data = path.read_bytes()
            if originals.get(path) == data.replace(b"\r\n", b"\n"):
                continue
            marker, header, body = data.decode("utf-8-sig").replace("\r\n", "\n").split("---\n", 2)
            if marker:
                raise ValueError("Missing Markdown frontmatter")
            meta = yaml.safe_load(header)
            meta["updated_at"] = utcnow()
            body = body.removesuffix("\n")
            if folder == "want_list":
                want = WantItem(**meta, formal_gap=body)
                if resolve_uri(root, want.file_uri) != path or want.status != "OPEN":
                    raise ValueError("Only open Want items may be edited")
                save_want(root, db, want)
            else:
                edges = [DependencyEdge(**edge) for edge in meta.pop("dependencies", [])]
                meta.update(verification_status="UNVERIFIED", verification_evidence={})
                card = BlackboardCard(**meta, statement=body)
                if resolve_uri(root, card.file_uri) != path:
                    raise ValueError("Card URI does not match file")
                drafts[card.id] = card, edges
                order.add(card.id, *(edge.depends_on_id for edge in edges))
    for card_id in order.static_order():
        if card_id in drafts:
            save_card(root, db, *drafts[card_id])
