from contextlib import closing
from hashlib import sha256

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from autoresearch.storage.blobs import put_blob
from autoresearch.storage.db import connect, transaction
from autoresearch.storage.references import scan_references, search_references


@pytest.fixture
def store(tmp_path):
    root = tmp_path / "topic.arproj"
    (root / "references").mkdir(parents=True)
    (root / "blobs").mkdir()
    with closing(connect(root)) as db:
        yield root, db


def test_pdf_page_citation(store):
    root, db = store
    pdf = PdfWriter()
    pdf.add_blank_page(300, 150)
    page = pdf.add_blank_page(300, 150)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 50 Td (orthogonal projection) Tj ET")
    page.replace_contents(stream)
    with (root / "references" / "paper.pdf").open("wb") as handle:
        pdf.write(handle)

    (doc,) = scan_references(root, db)
    assert doc["page_count"] == 2
    (hit,) = search_references(db, "orthogonal")
    assert hit["doc_id"] == doc["id"]
    assert hit["file_uri"] == "capsule://references/paper.pdf"
    assert "p. 2" in hit["section_label"]
    assert "orthogonal projection" in hit["content"]


def test_sections_and_rescan(store):
    root, db = store
    notes = root / "references" / "notes.md"
    notes.write_text("# Motivation\ncompactness", encoding="utf-8")
    tex = root / "references" / "proof.tex"
    tex.write_text(r"\section{Bounds}" + "\ncontraction", encoding="utf-8")
    assert len(scan_references(root, db)) == 2
    scan_references(root, db)
    (md_hit,) = search_references(db, "compactness")
    (tex_hit,) = search_references(db, "contraction")
    assert "Motivation" in md_hit["section_label"]
    assert "Bounds" in tex_hit["section_label"]

    notes.write_text("# Updated\ncoercivity\n该证明需要额外假设", encoding="utf-8")
    tex.unlink()
    (doc,) = scan_references(root, db)
    assert doc["sha256"] == sha256(notes.read_bytes()).hexdigest()
    assert not search_references(db, "compactness")
    assert not search_references(db, "contraction")
    assert search_references(db, "coercivity")[0]["filename"] == notes.name
    assert search_references(db, "证明")[0]["doc_id"] == doc["id"]


def test_overlapping_passages(store):
    root, db = store
    text = " ".join(f"w{i:03d}" for i in range(280))
    (root / "references" / "long.txt").write_text(text, encoding="utf-8")
    scan_references(root, db)
    passages = search_references(db, "w220")
    assert len(passages) == 2
    assert all("w220" in hit["content"] and len(hit["content"]) <= 1200 for hit in passages)
    assert len(search_references(db, "w220", top_k=1)) == 1


def test_blob_deduplication_and_invalid_names(store):
    root, db = store
    data = b"\x89PNG\r\n\x1a\n"
    digest = sha256(data).hexdigest()
    first = put_blob(root, db, "plot.png", data)
    duplicate = put_blob(root, db, "other.bin", data)
    assert first["sha256"] == duplicate["sha256"] == digest
    assert first["blob_uri"] == duplicate["blob_uri"] == f"capsule://blobs/{digest}.png"
    assert first["mime_type"] == "image/png"
    assert db.execute("SELECT count(*) FROM blobs").fetchone()[0] == 1
    (stored,) = (root / "blobs").iterdir()
    assert stored.read_bytes() == data
    for name in ("../escape.png", r"C:\private\plot.png", "/tmp/plot.png"):
        with pytest.raises(ValueError):
            put_blob(root, db, name, data)


def test_uncommitted_files_and_index_are_discarded(store):
    root, db = store
    (root / "references" / "book.md").write_text("boundaries", encoding="utf-8")
    with pytest.raises(RuntimeError, match="interrupted"), transaction(db):
        scan_references(root, db)
        put_blob(root, db, "plot.png", b"uncommitted")
        assert search_references(db, "boundaries")
        raise RuntimeError("interrupted")
    assert not search_references(db, "boundaries")
    assert not db.execute("SELECT * FROM ref_documents").fetchall()
    assert not db.execute("SELECT * FROM blobs").fetchall()
    assert not list((root / "blobs").iterdir())
