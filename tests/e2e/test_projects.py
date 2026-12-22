"""Exercise portable capsule registration and reference indexing through the public routes."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autoresearch.config import MachineConfig, config_path, load_config, save_config
from autoresearch.server import routes_projects, routes_system
from autoresearch.storage.capsule import create_capsule, load_manifest, manifest_bytes

PROJECTS = "/api/projects"
CONFIG = "/api/system/config"


def _machine(monkeypatch, root):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(root / "machine"))
    save_config(MachineConfig(default_workspace_dir=root / "topics"))


@pytest.fixture
def client(monkeypatch, tmp_path):
    _machine(monkeypatch, tmp_path / "first")
    app = FastAPI()
    app.include_router(routes_projects.router)
    app.include_router(routes_system.router)
    with TestClient(app) as api:
        yield api


@pytest.fixture
def topic(manifest):
    return manifest.model_dump(mode="json", include={"name", "problem", "model_policy"})


def _success(response):
    assert response.status_code in {200, 201}, response.text
    return response.json()


def test_parallel_limit_validation_and_persistence(client):
    config = _success(client.get(CONFIG))
    for count in (1, 128):
        config["tools"]["max_parallel_workers"] = count
        _success(client.put(CONFIG, json=config))
        assert _success(client.get(CONFIG))["tools"]["max_parallel_workers"] == count
    for invalid in (0, 129, 1.5, None):
        config["tools"]["max_parallel_workers"] = invalid
        assert client.put(CONFIG, json=config).status_code == 422
    assert _success(client.get(CONFIG))["tools"]["max_parallel_workers"] == 128


def test_model_switch_rejects_invalid_or_stale_edits(capsule, manifest):
    from autoresearch.config import register_project
    from autoresearch.server.app import create_app

    register_project(capsule)
    url = f"/api/projects/{manifest.project_id}/model-policy"
    old = manifest.model_policy.model_dump(mode="json")
    target = {**old, "default": {**old["default"], "model": "next"}}
    data = {"expected": old, "policy": target}
    with TestClient(create_app()) as api:
        assert api.put(url, json={**data, "restart": True}).status_code == 409
        for invalid in [
            {"strict_pin": False},
            {"halt_on_error": False},
            {"default": {**old["default"], "reasoning_effort": "persistent"}},
        ]:
            assert (
                api.put(url, json={"expected": old, "policy": {**target, **invalid}}).status_code
                == 422
            )
        assert load_manifest(capsule).model_policy == manifest.model_policy
        assert api.put(url, json=data).status_code == 200
        assert api.put(url, json=data).status_code == 409
        (capsule / "manifest.yaml").write_bytes(manifest_bytes(manifest))
        assert api.put(url, json=data).status_code == 409


def test_branch_pins_must_target_an_existing_agent_and_stay_project_local(capsule, manifest, topic):
    from contextlib import closing

    from autoresearch.config import register_project
    from autoresearch.engine.guardrails import get_checkpoint
    from autoresearch.models.tree import BranchNode
    from autoresearch.server.app import create_app
    from autoresearch.storage.capsule import insert_branch
    from autoresearch.storage.db import connect, transaction

    with closing(connect(capsule)) as db, transaction(db):
        insert_branch(
            capsule,
            db,
            BranchNode(
                id="B-001", title="A", hypothesis="A", niche_tag="A", epistemic_move="TOY_PROBE"
            ),
        )
    register_project(capsule)
    url = f"/api/projects/{manifest.project_id}/model-policy"
    old = topic["model_policy"]
    pin = {**old["default"], "model": "changed"}
    with TestClient(create_app()) as api:
        for overrides in [
            {"B-100": {"explorer": pin}},
            {"B-001": {}},
            {"B-001": {"director": pin}},
            {"B-001": {"synthesizer": pin}},
            {"B-001": {"critic": {**pin, "reasoning_effort": "persistent"}}},
        ]:
            policy = {**old, "default": pin, "branch_overrides": overrides}
            assert api.put(url, json={"expected": old, "policy": policy}).status_code == 422
        policy = {**old, "branch_overrides": {"B-001": {"explorer": pin}}}
        assert api.put("/api/system/model-defaults", json=policy).status_code == 422
        assert api.post(PROJECTS, json={**topic, "model_policy": policy}).status_code == 422
    assert load_manifest(capsule).model_policy == manifest.model_policy
    with closing(connect(capsule)) as db:
        assert get_checkpoint(db, "policy") is None
        assert not db.execute(
            "SELECT 1 FROM events WHERE event_type='MODEL_POLICY_CHANGED'"
        ).fetchone()


def test_machine_model_defaults_are_isolated(client, topic, tmp_path, monkeypatch):
    path = "/api/system/model-defaults"
    assert _success(client.get(path)) is None
    director = {"backend": "agy_cli", "model": "gemini-4-neon", "reasoning_effort": "xhigh"}
    policy = {
        **topic["model_policy"],
        "role_overrides": {"director": director, "manuscript": director},
    }
    saved = _success(client.put(path, json=policy))
    assert saved["role_overrides"]["critic"] is None
    first = _success(client.post(PROJECTS, json={**topic, "model_policy": saved}))
    _success(client.put(CONFIG, json=_success(client.get(CONFIG))))
    assert _success(client.get(path)) == saved
    with TestClient(client.app) as restarted:
        assert restarted.get(path).json() == saved
    for invalid in ({"strict_pin": False}, {"problem": topic["problem"]}, {"api_key": "invalid"}):
        assert client.put(path, json={**policy, **invalid}).status_code == 422
    assert _success(client.get(path)) == saved
    _success(client.put(path, json=topic["model_policy"]))
    assert _success(client.get(path))["role_overrides"]["director"] is None
    assert (
        load_manifest(Path(first["path"])).model_policy.for_role("director").model
        == "gemini-4-neon"
    )
    assert not (Path(first["path"]) / "model-defaults.json").exists()
    _machine(monkeypatch, tmp_path / "second")
    assert _success(client.get(path)) is None


def test_create_reopen_and_reject_duplicate_id(client, topic, tmp_path, manifest):
    assert _success(client.get(PROJECTS)) == []
    project = _success(client.post(PROJECTS, json=topic))
    assert Path(project["path"]).parent == load_config().default_workspace_dir
    assert project["run_state"]["status"] == "IDLE"
    assert project["counts"] == {"branches": 0, "cards": 0, "references": 0}
    assert client.post(PROJECTS, json=topic).status_code == 409
    reopened = _success(client.post(f"{PROJECTS}/open", json={"path": project["path"]}))
    assert reopened["project_id"] == project["project_id"]

    # A copied capsule must not redirect API requests for the original.
    manifest.project_id = project["project_id"]
    other = create_capsule(tmp_path / "copy.arproj", manifest)
    assert client.post(f"{PROJECTS}/open", json={"path": str(other)}).status_code == 409
    (registered,) = _success(client.get(PROJECTS))
    assert registered["path"] == project["path"]
    assert client.get(f"{PROJECTS}/missing/references").status_code == 404


def test_disabled_model_guard_is_rejected(client, topic):
    topic["model_policy"]["strict_pin"] = False
    assert client.post(PROJECTS, json=topic).status_code == 422
    assert not _success(client.get(PROJECTS))


def test_manifest_edit_cannot_redirect_another_project(client, topic):
    first = _success(client.post(PROJECTS, json=topic))
    second = _success(client.post(PROJECTS, json={**topic, "name": "Second"}))
    root = Path(first["path"])
    modified = load_manifest(root)
    modified.project_id = second["project_id"]
    (root / "manifest.yaml").write_bytes(manifest_bytes(modified))
    assert client.get(f"{PROJECTS}/{first['project_id']}/references").status_code == 404
    response = client.post(
        f"{PROJECTS}/{second['project_id']}/references/upload",
        files={"file": ("private.md", b"Correct destination")},
    )
    _success(response)
    assert (Path(second["path"]) / "references" / "private.md").is_file()
    assert not (root / "references" / "private.md").exists()


def test_open_existing_folder_indexes_local_notes(client, capsule, manifest):
    note = capsule / "references" / "local.tex"
    note.write_text(r"\section{Operators} Compactness", encoding="utf8")
    opened = _success(client.post(f"{PROJECTS}/open", json={"path": str(capsule)}))
    assert opened["project_id"] == manifest.project_id
    assert Path(opened["path"]) == capsule
    result = _success(
        client.get(f"{PROJECTS}/{manifest.project_id}/references", params={"q": "Compactness"})
    )
    assert result["hits"][0]["file_uri"] == "capsule://references/local.tex"


def test_cross_machine_transfer_with_reference(client, topic, tmp_path, monkeypatch):
    project = _success(client.post(PROJECTS, json=topic))
    base = f"{PROJECTS}/{project['project_id']}"
    content = b"# Assumptions\nThe operator has compact resolvent."
    _success(client.post(f"{base}/references/upload", files={"file": ("notes.md", content)}))
    response = client.post(f"{base}/pack")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    with ZipFile(BytesIO(response.content)) as archive:
        assert not any(
            p.endswith(("machine.yaml", "-wal", "-shm", ".lock")) for p in archive.namelist()
        )
        assert archive.read(f"{Path(project['path']).name}/references/notes.md") == content

    _machine(monkeypatch, tmp_path / "second")
    assert client.get(f"{base}/references").status_code == 404
    bundle = {"file": ("transfer.zip", response.content, "application/zip")}
    restored = _success(client.post(f"{PROJECTS}/import", files=bundle))
    assert restored["project_id"] == project["project_id"]
    assert restored["model_policy"] == project["model_policy"]
    assert restored["path"] != project["path"]
    assert Path(restored["path"]).parent == load_config().default_workspace_dir
    assert restored["counts"]["references"] == 1
    found = _success(client.get(f"{base}/references", params={"q": "resolvent"}))
    (doc,) = found["documents"]
    (hit,) = found["hits"]
    assert doc["file_uri"] == hit["file_uri"] == "capsule://references/notes.md"
    assert hit["section_label"] == "Assumptions" and "compact resolvent" in hit["content"]


def test_rejected_upload_leaves_no_file_or_index_record(client, topic):
    project = _success(client.post(PROJECTS, json=topic))
    refs = f"{PROJECTS}/{project['project_id']}/references"
    root = Path(project["path"])
    for filename in ("../escape.md", "context.py", "broken.pdf"):
        response = client.post(f"{refs}/upload", files={"file": (filename, b"not a PDF")})
        assert 400 <= response.status_code < 500, response.text
    assert not (root / "escape.md").exists()
    assert not list((root / "references").iterdir())
    assert _success(client.get(refs)) == {"documents": [], "hits": []}


def test_preferences_cannot_repoint_recent_projects(client, topic, monkeypatch):
    monkeypatch.setenv("LOCAL_EXA_TEST_KEY", "machine-private-placeholder")
    project = _success(client.post(PROJECTS, json=topic))
    settings = _success(client.get(CONFIG))
    settings["tools"]["exa_api_key_env"] = "LOCAL_EXA_TEST_KEY"
    settings["recent_projects"] = []
    _success(client.put(CONFIG, json=settings))
    assert _success(client.get(CONFIG))["tools"]["exa_api_key_env"] == "LOCAL_EXA_TEST_KEY"
    assert [entry.path for entry in load_config().recent_projects] == [Path(project["path"])]
    assert "machine-private-placeholder" not in config_path().read_text(encoding="utf8")
    assert "LOCAL_EXA_TEST_KEY" not in (Path(project["path"]) / "manifest.yaml").read_text(
        encoding="utf8"
    )
