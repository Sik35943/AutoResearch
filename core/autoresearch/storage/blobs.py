"""Content-addressed, immutable capsule files. The caller owns the transaction."""

import hashlib
import mimetypes
import re
import sqlite3
from pathlib import Path

from .capsule import resolve_uri
from .db import stage_write, utcnow


def put_blob(
    root: Path,
    db: sqlite3.Connection,
    filename: str,
    data: bytes,
    source_branch_id: str | None = None,
    caption: str | None = None,
) -> dict:
    """Reuse the original metadata and URI even for differently named duplicates."""
    if (
        not filename
        or re.search(r'[\\/:*?"<>|\x00-\x1f]', filename)
        or filename.endswith((".", " "))
        or re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9]) *(?:\.|$)", filename, re.IGNORECASE)
    ):
        raise ValueError("A portable blob filename is required")

    digest = hashlib.sha256(data).hexdigest()
    existing = db.execute("SELECT * FROM blobs WHERE sha256=?", (digest,)).fetchone()
    ext = Path(filename).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,16}", ext):
        ext = ".bin"
    uri = existing["blob_uri"] if existing else f"capsule://blobs/{digest}{ext}"
    if not re.fullmatch(rf"capsule://blobs/{digest}\.[a-z0-9]{{1,16}}", uri):
        raise ValueError("Invalid blob URI")
    path = resolve_uri(root, uri)
    if path.exists():
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("Corrupt blob content")
    else:
        stage_write(db, path, data)

    if not existing:
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        db.execute(
            """INSERT INTO blobs(sha256, filename, mime_type, byte_size, blob_uri,
                                  source_branch_id, caption, created_at)
               VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(sha256) DO NOTHING""",
            (digest, filename, mime, len(data), uri, source_branch_id, caption, utcnow()),
        )
        existing = db.execute("SELECT * FROM blobs WHERE sha256=?", (digest,)).fetchone()
    return dict(existing)
