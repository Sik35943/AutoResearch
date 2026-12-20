"""Incremental per-capsule reference index. Callers own write transactions."""

import hashlib
import re
import sqlite3
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader

from .capsule import resolve_uri, to_uri
from .db import utcnow

SUPPORTED = frozenset({".pdf", ".tex", ".md", ".txt"})
CHUNK_SIZE, OVERLAP = 1200, 160
HEADINGS = {
    ".md": re.compile(r"^ {0,3}#{1,6}[ \t]+(.+)", re.MULTILINE),
    ".tex": re.compile(r"\\(?:chapter|(?:sub)*section)\*?\{([^}\n]+)\}"),
}


def _extract(suffix: str, data: bytes) -> tuple[int, list[tuple[str, str]]]:
    if suffix == ".pdf":
        reader = PdfReader(BytesIO(data))
        pages = [(f"p. {n}", p.extract_text() or "") for n, p in enumerate(reader.pages, 1)]
        return len(pages), pages

    text = data.decode("utf-8-sig")
    start, label = 0, "Text"
    sections = []
    if suffix in HEADINGS:
        for match in HEADINGS[suffix].finditer(text):
            sections.append((label, text[start : match.start()]))
            start, label = match.start(), match[1].strip()
    sections.append((label, text[start:]))
    return 1, sections


def _chunks(sections: list[tuple[str, str]]) -> Iterator[tuple[str, str]]:
    for label, text in sections:
        for offset in range(0, len(text), CHUNK_SIZE - OVERLAP):
            content = text[offset : offset + CHUNK_SIZE]
            if content.strip():
                yield label, content
            if offset + CHUNK_SIZE >= len(text):
                break


def _files(root: Path) -> Iterator[tuple[str, Path]]:
    def fail(exc: OSError) -> None:
        # An inaccessible directory must not be mistaken for a directory deletion.
        raise exc

    folder = resolve_uri(root, "capsule://references")
    for parent, dirs, names in folder.walk(on_error=fail):
        dirs[:] = [d for d in dirs if not (parent / d).is_junction()]
        for name in names:
            path = parent / name
            if (
                path.suffix.lower() not in SUPPORTED
                or path.is_symlink()
                or not path.is_file()
                or path.stat().st_nlink > 1
            ):
                continue
            uri = to_uri(root, path)
            yield uri, resolve_uri(root, uri)


def scan_references(root: Path, db: sqlite3.Connection) -> list[dict]:
    """Rescan local documents, preserving IDs and index times of unchanged files."""
    old = {row["file_uri"]: row for row in db.execute("SELECT * FROM ref_documents")}
    for uri, path in _files(root):
        previous = old.pop(uri, None)
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if previous and previous["sha256"] == digest:
            continue
        try:
            pages, sections = _extract(path.suffix.lower(), data)
        except Exception as exc:
            # PDF parsers can raise a wide range of errors on malformed files.
            raise ValueError(f"Could not read reference {uri}") from exc
        doc = previous["id"] if previous else "ref_" + hashlib.sha256(uri.encode()).hexdigest()
        db.execute("DELETE FROM ref_chunks_fts WHERE doc_id=?", (doc,))
        db.execute(
            """INSERT INTO ref_documents(id, filename, file_uri, sha256, page_count, indexed_at)
               VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               sha256=excluded.sha256, page_count=excluded.page_count, indexed_at=excluded.indexed_at""",
            (doc, path.name, uri, digest, pages, utcnow()),
        )
        db.executemany(
            "INSERT INTO ref_chunks_fts(doc_id,filename,section_label,content) VALUES(?,?,?,?)",
            ((doc, path.name, label, text) for label, text in _chunks(sections)),
        )
    for previous in old.values():
        db.execute("DELETE FROM ref_chunks_fts WHERE doc_id=?", (previous["id"],))
        db.execute("DELETE FROM ref_documents WHERE id=?", (previous["id"],))
    return [dict(row) for row in db.execute("SELECT * FROM ref_documents ORDER BY file_uri")]


def search_references(db: sqlite3.Connection, query: str, top_k: int = 6) -> list[dict]:
    """Rank passages by FTS5 BM25. Treat user and agent input as literal search terms."""
    terms = list(dict.fromkeys(re.findall(r"[^\W_]+", query)))[:32]
    if not terms or top_k <= 0:
        return []
    expression = " OR ".join(f'"{term}"' for term in terms)
    select = """SELECT f.doc_id, f.filename, d.file_uri, f.section_label, f.content
                FROM ref_chunks_fts AS f JOIN ref_documents AS d ON d.id=f.doc_id"""
    results = db.execute(
        select + " WHERE ref_chunks_fts MATCH ? ORDER BY rank, f.rowid LIMIT ?",
        (expression, top_k),
    ).fetchall()
    # unicode61 treats a whole sequence of Han characters as a single token.
    if not results and re.search(r"[\u3400-\u9fff]", query):
        results = db.execute(
            select + " WHERE instr(f.content, ?) > 0 ORDER BY f.rowid LIMIT ?",
            (query.strip(), top_k),
        ).fetchall()
    return [dict(row) for row in results]
