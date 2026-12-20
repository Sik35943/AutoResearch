"""End-to-end project filtering with real routing, WebSocket and plot generation."""

from io import BytesIO

from fastapi.testclient import TestClient
from pypdf import PdfWriter

from autoresearch.backends.mock import MockBackend
from autoresearch.config import MachineConfig, save_config
from autoresearch.server.app import create_app


def test_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "machine"))
    save_config(MachineConfig(default_workspace_dir=tmp_path / "projects"))
    mock = MockBackend(
        [
            {
                "initial_axioms": [],
                "known_barriers": [],
                "hidden_assumptions": [],
                "branches": [
                    {
                        "title": "probe",
                        "epistemic_move": "TOY_PROBE",
                        "niche_tag": "small",
                        "hypothesis": "square",
                    },
                    {
                        "title": "test",
                        "epistemic_move": "REFORMULATION",
                        "niche_tag": "large",
                        "hypothesis": "test",
                    },
                ],
            },
            {
                "outcome": "SUBMIT_CANDIDATE",
                "summary_markdown": "$x^2$",
                "candidate_cards": [
                    {
                        "tier": "L2",
                        "title": "Test bound",
                        "statement": "$1^2=1$",
                        "card_type": "lemma",
                        "repro_script": "import matplotlib.pyplot as p\np.plot([0,1],[0,1])\nassert 1**2==1\np.savefig('outputs/plot.png')",
                    }
                ],
            },
            {"verdict": "PROMOTE_L2", "reason": "checked finite case"},
        ]
    )
    with TestClient(create_app(backend=mock)) as client:

        def new(name):
            res = client.post(
                "/api/projects",
                json={
                    "name": name,
                    "problem": {"title": name, "statement": "Question"},
                    "model_policy": {"default": {"backend": "codex_cli", "model": "test-1"}},
                    "execution": {"max_iterations": 1, "enabled_tools": {"exa_search": False}},
                },
            )
            assert res.status_code == 201, res.text
            return "/api/projects/" + res.json()["project_id"]

        a, b = new("topic-a"), new("topic-b")
        pdf = PdfWriter()
        pdf.add_blank_page(100, 200)
        data = BytesIO()
        pdf.write(data)
        with client.websocket_connect(a.replace("/api/", "/ws/") + "?after=1") as ws:
            response = client.post(
                a + "/references/upload",
                files={"file": ("private.pdf", data.getvalue(), "application/pdf")},
            )
            assert response.status_code == 201, response.text
            assert ws.receive_json()["event_type"] == "REFERENCE_INDEXED"
            assert client.get(a + "/references").json()["documents"][0]["page_count"] == 1
            assert client.get(b + "/references").json() == {"documents": [], "hits": []}
            assert client.post(a + "/run").status_code == 202
            events = []
            for _ in range(40):
                event = ws.receive_json()
                events.append(event["event_type"])
                if event["event_type"] in (
                    "RUN_PAUSED",
                    "RUN_COMPLETED",
                    "RUN_HALTED_ON_ERROR",
                    "TASK_FAILED",
                ):
                    break
            assert "CARD_PROMOTED" in events and "RUN_PAUSED" in events, event
            assert event["payload"]["reason"] == "iterations"
        assert client.get(a + "/blackboard").json()["cards"][0]["tier"] == "L2"
        assert client.get(b + "/blackboard").json() == {
            "cards": [],
            "dependencies": [],
            "wants": [],
        }
        assert client.get(b + "/tree").json()["nodes"] == []
        assert client.get(b + "/branches/B-001").status_code == 404
        node = client.get(a + "/branches/B-001").json()
        assert node["notes"] == "$x^2$" and node["scripts"]
        uri = "/blobs/" + node["blobs"][0]["sha256"]
        png = client.get(a + uri)
        assert png.status_code == 200 and png.headers["content-type"] == "image/png"
        assert png.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert client.get(b + uri).status_code == 404
        assert [e["event_type"] for e in client.get(b + "/events").json()] == ["PROJECT_CREATED"]
        assert (
            client.get(
                "/api/system/config", headers={"Origin": "https://example.invalid"}
            ).status_code
            == 403
        )
        assert (
            client.get("/api/system/config", headers={"Host": "example.invalid"}).status_code == 400
        )
