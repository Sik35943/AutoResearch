"""Live read models and scoped file responses using a temporary machine registry."""

from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autoresearch.config import register_project
from autoresearch.engine.guardrails import checkpoint
from autoresearch.models.tree import BranchNode
from autoresearch.server import routes_data, ws
from autoresearch.storage.blobs import put_blob
from autoresearch.storage.capsule import insert_branch, resolve_uri
from autoresearch.storage.db import connect, emit, transaction


@pytest.fixture
def api(tmp_path, capsule, manifest, monkeypatch):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "machine"))
    register_project(capsule)
    app = FastAPI()
    app.include_router(routes_data.router)
    app.include_router(ws.router)
    with TestClient(app) as client:
        yield client, f"/api/projects/{manifest.project_id}"


def test_tree_crossover_and_detail(api, capsule):
    client, prefix = api
    with closing(connect(capsule)) as db, transaction(db):
        for branch_id, parents in [("B-001", []), ("B-002", []), ("S", ["B-001", "B-002"])]:
            node = BranchNode(
                id=branch_id,
                title="Study",
                hypothesis="Hypothesis",
                niche_tag="test",
                epistemic_move="SYNTHESIS" if parents else "REFORMULATION",
                merged_from=parents,
            )
            insert_branch(capsule, db, node)
        checkpoint(db, "elapsed", 12.5)
        blob = put_blob(capsule, db, "plot.svg", b"<svg/>", "B-001")
        emit(db, "BLOB_ADDED", blob, branch_id="S")
    script = capsule / "branches" / "S" / "scripts" / "proof.py"
    script.write_text("assert True", encoding="utf8")
    tree = client.get(prefix + "/tree").json()
    assert tree["run_state"]["elapsed_seconds"] == 12.5
    assert tree["edges"] == [{"source": "B-001", "target": "S"}, {"source": "B-002", "target": "S"}]
    assert tree["nodes"][-1]["merged_from"] == ["B-001", "B-002"]
    response = client.get(prefix + "/branches/S")
    assert response.status_code == 200
    detail = response.json()
    assert detail["branch"]["title"] == "Study" and "Hypothesis" in detail["brief"]
    assert detail["scripts"] == [
        {
            "name": "proof.py",
            "uri": "capsule://branches/S/scripts/proof.py",
            "content": "assert True",
        }
    ]
    assert detail["blobs"] == [blob]
    assert all(event["branch_id"] == "S" for event in detail["logs"])
    assert client.get(prefix + "/branches/unknown").status_code == 404
    assert client.get("/api/projects/unregistered/tree").status_code == 404


def test_artifact_scope_inline_download_and_svg_sandbox(api, capsule):
    client, prefix = api
    work = capsule / "artifacts" / "paper draft"
    work.mkdir()
    (work / "main.tex").write_text(r"\alpha", encoding="utf8")
    (work / "main.pdf").write_bytes(b"%PDF")
    (work / "danger.html").write_bytes(b"<script></script>")
    (capsule / "references" / "private.tex").write_bytes(b"private")
    artifacts = {item["name"]: item for item in client.get(prefix + "/artifacts").json()}
    assert set(artifacts) == {"main.tex", "main.pdf"}
    assert artifacts["main.pdf"]["uri"] == "capsule://artifacts/paper draft/main.pdf"
    assert client.get(artifacts["main.tex"]["url"]).text == r"\alpha"
    pdf = client.get(artifacts["main.pdf"]["url"])
    assert pdf.content == b"%PDF" and pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"].startswith("inline")
    attachment = client.get(artifacts["main.pdf"]["url"] + "?download=1")
    assert attachment.headers["content-disposition"].startswith("attachment")
    for invalid in (
        "paper%20draft/danger.html",
        "%2e%2e/references/private.tex",
        "..%5Creferences/private.tex",
    ):
        assert client.get(prefix + "/artifacts/" + invalid).status_code == 404
    with closing(connect(capsule)) as db, transaction(db):
        plot = put_blob(capsule, db, "plot.svg", b"<svg/>")
        unknown = put_blob(capsule, db, "unsafe.html", b"<script></script>")
    response = client.get(prefix + "/blobs/" + plot["sha256"])
    assert response.headers["content-type"] == "image/svg+xml"
    assert "sandbox" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert (
        client.get(prefix + "/blobs/" + unknown["sha256"]).headers["content-type"]
        == "application/octet-stream"
    )
    resolve_uri(capsule, plot["blob_uri"]).write_bytes(b"corrupted")
    assert client.get(prefix + "/blobs/" + plot["sha256"]).status_code == 409


def test_event_cursor_replays_committed_rows_and_follows_new_writes(api, capsule, manifest):
    client, prefix = api
    with closing(connect(capsule)) as db:
        with pytest.raises(ValueError), transaction(db):
            emit(db, "UNCOMMITTED")
            raise ValueError("rollback")
        seq = emit(db, "FIRST", {"value": 2})
        path = f"/ws/projects/{manifest.project_id}"
        with client.websocket_connect(f"{path}?after={seq - 1}") as socket:
            first = socket.receive_json()
            assert first["seq"] == seq and first["payload"] == {"value": 2}
            next_seq = emit(db, "SECOND")
            second = socket.receive_json()
            assert second["seq"] == next_seq
        with client.websocket_connect(f"{path}?after={seq}") as socket:
            assert socket.receive_json() == second
    assert client.get(prefix + f"/events?after={seq}").json() == [second]
    assert all(
        event["event_type"] != "UNCOMMITTED" for event in client.get(prefix + "/events").json()
    )
    with pytest.raises(ValueError, match="identity changed"):
        routes_data.read_events(capsule, "different-project", 0, 128)
