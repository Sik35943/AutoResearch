import pytest

from autoresearch.models.manifest import Manifest
from autoresearch.storage.capsule import create_capsule
from autoresearch.tools import exa_credentials


@pytest.fixture(autouse=True)
def isolated_machine_home(tmp_path, monkeypatch):
    """Keep local preferences and installed tools out of every test fixture."""
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "test-machine"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    monkeypatch.delenv("EXA_API_KEY", raising=False)


@pytest.fixture
def exa_mcp_file(tmp_path, monkeypatch):
    """Simulate the user-scoped Windows store on all test platforms."""
    path = tmp_path / "key.dpapi"
    path.write_text("abcd")
    monkeypatch.setattr(exa_credentials, "_mcp_path", lambda: path)
    monkeypatch.setattr(exa_credentials, "_unprotect", lambda blob: "local-test-secret")
    return path


@pytest.fixture
def manifest():
    return Manifest(
        name="Example",
        problem={"title": "Example", "statement": "Find invariants."},
        model_policy={
            "default": {"backend": "codex_cli", "model": "pinned-1", "reasoning_effort": "medium"}
        },
    )


@pytest.fixture
def capsule(tmp_path, manifest):
    return create_capsule(tmp_path / "example.arproj", manifest)
