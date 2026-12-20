"""Offline coverage for managed LaTeX (Tectonic) provisioning and tamper checks."""

import hashlib
import io
import zipfile
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autoresearch.server import routes_system
from autoresearch.tools import latex_runner, latex_setup


def _fake_zip(payload: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("tectonic.exe", payload)
    return buf.getvalue()


def _mock_stream(monkeypatch, data: bytes):
    class Response:
        def raise_for_status(self):
            return None

        def iter_bytes(self):
            yield data

    @contextmanager
    def stream(*args, **kwargs):
        yield Response()

    monkeypatch.setattr(latex_setup.httpx, "stream", stream)


def test_install_latex_verifies_hash_and_detects_managed_binary(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(latex_runner.shutil, "which", lambda name: None)
    asset = f"tectonic-{latex_setup._VERSION}-x86_64-pc-windows-msvc.zip"
    binary_bytes = b"fake-tectonic-binary"
    archive_bytes = _fake_zip(binary_bytes)
    monkeypatch.setattr(latex_setup, "_asset", lambda: asset)
    monkeypatch.setitem(latex_setup._SHA256, asset, hashlib.sha256(archive_bytes).hexdigest())
    monkeypatch.setattr(latex_setup, "_verify_binary", lambda binary, cwd: None)
    _mock_stream(monkeypatch, archive_bytes)

    assert latex_setup.latex_installable()
    assert latex_runner.detect_latex() is None

    latex_setup.install_latex()
    managed = latex_setup.managed_latex()
    assert managed is not None
    assert latex_runner.detect_latex() == "tectonic"
    assert not latex_setup.latex_installable()

    # Tampering with the managed binary must invalidate discovery.
    from pathlib import Path

    Path(managed).write_bytes(b"tampered")
    assert latex_setup.managed_latex() is None
    assert latex_runner.detect_latex() is None


def test_install_latex_rejects_bad_sha256(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "home"))
    asset = f"tectonic-{latex_setup._VERSION}-x86_64-pc-windows-msvc.zip"
    monkeypatch.setattr(latex_setup, "_asset", lambda: asset)
    _mock_stream(monkeypatch, _fake_zip(b"wrong-content"))

    with pytest.raises(RuntimeError, match="SHA-256"):
        latex_setup.install_latex()
    assert latex_setup.managed_latex() is None


def test_install_latex_route_requires_confirm_and_runs(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTORESEARCH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(latex_runner.shutil, "which", lambda name: None)
    installed = {"ready": False}
    monkeypatch.setattr(routes_system, "detect_latex", lambda: "tectonic" if installed["ready"] else None)

    def fake_install():
        installed["ready"] = True

    monkeypatch.setattr(routes_system, "install_latex", fake_install)
    app = FastAPI()
    app.include_router(routes_system.router)
    with TestClient(app) as client:
        denied = client.post("/api/system/tools/latex/install", json={"confirm": True})
        assert denied.status_code == 403
        ok = client.post(
            "/api/system/tools/latex/install",
            json={"confirm": True},
            headers={"X-AutoResearch-Install": "confirm"},
        )
        assert ok.status_code == 200 and ok.json() == {"installed": True}
