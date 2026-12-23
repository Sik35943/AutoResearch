"""Check Exa discovery and use with synthetic keys and no external requests."""

import json
import os
import sys
from pathlib import Path

import httpx
import pytest

from autoresearch.config import MachineConfig
from autoresearch.engine.guardrails import clean
from autoresearch.tools import exa_credentials
from autoresearch.tools.exa_search import exa_search
from autoresearch.tools.registry import allowed_tools, tool_manifest


async def test_mcp_key_is_used_only_for_exa(exa_mcp_file, manifest, tmp_path):
    config = MachineConfig()
    report = tool_manifest(config)
    assert report["exa"] and report["exa_status"] == "configured"
    assert report["exa_source"] == "exa_mcp"
    assert "local-test-secret" not in json.dumps(report) + config.model_dump_json()
    assert "local-test-secret" not in repr(exa_credentials.resolve_exa_credential())
    assert clean("key=local-test-secret", tmp_path, config) == "key=[redacted]"
    assert "exa_search" in allowed_tools(config, manifest.execution, "director")
    manifest.execution.enabled_tools.exa_search = False
    assert "exa_search" not in allowed_tools(config, manifest.execution, "director")

    def respond(request):
        assert str(request.url) == "https://api.exa.ai/search"
        assert request.headers["x-api-key"] == "local-test-secret"
        assert b"local-test-secret" not in request.content
        return httpx.Response(200, json={"results": []})

    result = await exa_search("research", transport=httpx.MockTransport(respond))
    assert result["available"] and "EXA_API_KEY" not in os.environ


def test_environment_precedence_and_explicit_variable(monkeypatch):
    def unexpected():
        pytest.fail("The local key should not be consulted")

    monkeypatch.setattr(exa_credentials, "_mcp_path", unexpected)
    monkeypatch.setenv("EXA_API_KEY", " env-secret ")
    credential = exa_credentials.resolve_exa_credential()
    assert credential.source == "environment" and credential.key == "env-secret"
    monkeypatch.setenv("CUSTOM_EXA", "  ")
    config = MachineConfig(tools={"exa_api_key_env": "CUSTOM_EXA"})
    report = tool_manifest(config)
    assert not report["exa"] and report["exa_status"] == "disabled (missing CUSTOM_EXA)"


async def test_bad_file_disables_requests_and_recheck_recovers(exa_mcp_file):
    exa_mcp_file.write_text("invalid-data")
    config = MachineConfig()
    report = tool_manifest(config)
    assert not report["exa"] and report["exa_source"] == "exa_mcp"
    result = await exa_search(
        "research", transport=httpx.MockTransport(lambda _: pytest.fail("unexpected call"))
    )
    assert result["status"] == report["exa_status"]
    assert "invalid-data" not in json.dumps(result)
    exa_mcp_file.write_text("abcd")
    assert tool_manifest(config)["exa"]
    exa_mcp_file.unlink()
    assert not tool_manifest(config)["exa"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_windows_powershell_secure_string_format():
    import win32crypt

    path = Path(os.environ["LOCALAPPDATA"]) / "ExaMCP" / "key.dpapi"
    path.parent.mkdir(parents=True)
    blob = win32crypt.CryptProtectData("test-key".encode("utf-16-le"), None, None, None, None, 1)
    path.write_text(blob.hex(), encoding="utf-8-sig")
    assert exa_credentials.resolve_exa_credential().key == "test-key"
    path.write_text("deadbeef")
    assert not exa_credentials.resolve_exa_credential().key
