import pytest

from autoresearch.models.manifest import Manifest
from autoresearch.storage.capsule import create_capsule


@pytest.fixture(autouse=True)
def isolated_machine_home(tmp_path, monkeypatch):
    """Keep local preferences and installed tools out of every test fixture."""
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "test-machine"))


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
