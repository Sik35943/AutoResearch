import pytest
from fastapi.testclient import TestClient

from autoresearch.backends.codex_models import CatalogError, CodexModel
from autoresearch.server import routes_system
from autoresearch.server.app import create_app
from autoresearch.tools import formal_verifiers


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path))
    with TestClient(create_app()) as c:
        yield c


def test_model_endpoint(monkeypatch, client):
    async def catalog(cli):
        assert cli.binary == "codex" and cli.auth_mode == "subscription"
        return [
            CodexModel(model="sample", display_name="Sample", is_default=False, efforts=["medium"])
        ]

    monkeypatch.setattr(routes_system, "list_codex_models", catalog)
    r = client.get("/api/system/codex/models")
    assert r.status_code == 200
    assert r.json()[0]["model"] == "sample" and r.headers["cache-control"] == "no-store"

    async def unavailable(cli):
        raise CatalogError("offline")

    monkeypatch.setattr(routes_system, "list_codex_models", unavailable)
    assert client.get("/api/system/codex/models").status_code == 503


@pytest.mark.parametrize("tool", ["lean4", "z3"])
def test_installation_requires_explicit_confirmation(client, monkeypatch, tool):
    installed = []

    def availability():
        return {k: k in installed for k in ("lean4", "z3")}

    monkeypatch.setattr(routes_system, "formal_capabilities", availability)
    monkeypatch.setattr(routes_system, "install_lean", lambda: installed.append("lean4"))
    monkeypatch.setattr(routes_system, "install_z3", lambda: installed.append("z3"))
    route = f"/api/system/tools/{tool}/install"
    headers = {"X-AutoResearch-Install": "confirm"}
    # The optional static site mounted at "/" returns 404 for unknown GETs.
    assert client.get(route).status_code in (404, 405)
    assert client.post(route, json={"confirm": True}).status_code == 403
    assert client.post(route, headers=headers, json={"confirm": False}).status_code == 403
    assert client.post(route, headers=headers, json={"confirm": "true"}).status_code == 422
    assert (
        client.post(route, headers=headers, json={"confirm": True, "command": "extra"}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/system/tools/unknown/install", headers=headers, json={"confirm": True}
        ).status_code
        == 422
    )
    assert (
        client.post(
            route, headers={**headers, "Origin": "https://example.com"}, json={"confirm": True}
        ).status_code
        == 403
    )
    assert not installed
    for _ in range(2):
        assert client.post(route, headers=headers, json={"confirm": True}).json() == {
            "installed": True
        }
    assert installed == [tool]


def test_managed_solver_is_used(monkeypatch, tmp_path):
    monkeypatch.setattr(formal_verifiers, "managed_z3", lambda: ["managed-python", "-I"])
    monkeypatch.setattr(formal_verifiers, "managed_lean", lambda: ["managed-lean"])

    def probe(cmd, cwd, t):
        return cmd

    monkeypatch.setattr(formal_verifiers, "_run", probe)
    assert formal_verifiers.formal_capabilities() == {"lean4": True, "z3": True}
    assert formal_verifiers.verify_formal(tmp_path, "z3", "(assert false)")[:3] == [
        "managed-python",
        "-I",
        "-c",
    ]
    assert (
        formal_verifiers.verify_formal(tmp_path, "lean4", "example : True := trivial")[0]
        == "managed-lean"
    )
