"""Search only the current capsule, picking up edits from the local filesystem."""

from contextlib import closing
from pathlib import Path

from ..storage.db import connect, transaction
from ..storage.references import scan_references, search_references


def ref_search(root: Path, query: str, top_k: int = 6) -> list[dict]:
    with closing(connect(root)) as db, transaction(db):
        scan_references(root, db)
        return search_references(db, query, top_k)
