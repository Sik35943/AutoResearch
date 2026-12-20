"""Agent-facing tool contracts, with no external calls or installed compilers required."""

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import httpx
import pytest

from autoresearch.tools import formal_verifiers, latex_runner
from autoresearch.tools.exa_search import exa_search
from autoresearch.tools.ref_search import ref_search


def test_ref_search_refreshes_passages(capsule):
    note = capsule / "references" / "topic.md"
    note.write_text("# Context\nFirst obstruction", encoding="utf8")
    (passage,) = ref_search(capsule, "obstruction")
    assert passage["section_label"] == "Context"
    assert passage["file_uri"] == "capsule://references/topic.md"
    assert "First obstruction" in passage["content"]
    note.write_text("# New\nDifferent boundary", encoding="utf8")
    assert not ref_search(capsule, "obstruction")
    assert ref_search(capsule, "boundary", top_k=1)[0]["doc_id"] == passage["doc_id"]
    note.unlink()
    assert not ref_search(capsule, "boundary")


async def test_exa_missing_credential_makes_no_request(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    transport = httpx.MockTransport(lambda _: pytest.fail("unexpected Exa call"))
    response = await exa_search("barriers", transport=transport)
    assert not response["available"] and not response["results"]
    assert response["status"] == "disabled (missing EXA_API_KEY)"


async def test_exa_filters_domains_and_reduces_results(monkeypatch):
    monkeypatch.setenv("RESEARCH_TEST_KEY", "test-secret")

    def search(request):
        assert request.method == "POST" and str(request.url) == "https://api.exa.ai/search"
        assert request.headers["x-api-key"] == "test-secret"
        body = json.loads(request.content)
        assert body["query"] == "barriers" and body["numResults"] == 2
        assert body["includeDomains"] == ["arxiv.org"]
        assert "highlights" in body["contents"]
        assert b"test-secret" not in request.content
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "No web URL", "url": "file:///private/document"},
                    {
                        "title": "A barrier",
                        "url": "https://arxiv.org/abs/1234.5678",
                        "publishedDate": "2024-01-01",
                        "highlights": ["A precise obstruction"],
                        "text": "unrequested full content",
                    },
                ]
            },
        )

    response = await exa_search(
        "barriers",
        2,
        api_key_env="RESEARCH_TEST_KEY",
        domains=["arxiv.org"],
        transport=httpx.MockTransport(search),
    )
    assert response["available"]
    (result,) = response["results"]
    assert result["title"] == "A barrier"
    assert result["url"] == "https://arxiv.org/abs/1234.5678"
    assert result["published_date"] == "2024-01-01"
    assert result["highlights"] == ["A precise obstruction"]
    assert "text" not in result


@pytest.mark.parametrize("response_json", [{"results": "broken"}, {"unexpected": []}])
async def test_exa_malformed_response(monkeypatch, response_json):
    monkeypatch.setenv("EXA_API_KEY", "test-secret")
    result = await exa_search(
        "barriers",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response_json)),
    )
    assert not result["available"] and not result["results"]


async def test_exa_error_does_not_disclose_key(monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "test-secret")
    calls = []

    def reject(request):
        calls.append(request.url)
        return httpx.Response(429, json={"error": "Rejected test-secret"})

    result = await exa_search("barriers", transport=httpx.MockTransport(reject))
    assert len(calls) == 1 and not result["results"]
    assert "429" in result["status"]
    assert "test-secret" not in json.dumps(result)


def test_optional_tools_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    monkeypatch.setattr(importlib.util, "find_spec", lambda _: None)
    (tmp_path / "main.tex").write_text("Document")
    for result in [
        formal_verifiers.verify_formal(tmp_path, "lean4", "example : True := trivial"),
        formal_verifiers.verify_formal(tmp_path, "z3", "(check-sat)"),
        latex_runner.compile_latex(tmp_path),
    ]:
        assert not result["available"]
        assert result["exit_code"] is None


def test_lean_command_in_temporary_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda tool: "lean" if tool == "lean" else None)
    proof = "theorem probe : True := trivial"

    def run(argv, cwd, timeout_seconds):
        assert timeout_seconds == 5 and Path(argv[0]).name == "lean"
        assert Path(cwd) != tmp_path
        assert any(p.read_text(encoding="utf8") == proof for p in Path(cwd).glob("*.lean"))
        return {"available": True, "exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(formal_verifiers, "_run", run)
    result = formal_verifiers.verify_formal(tmp_path, "lean4", proof, 5)
    assert result["available"] and result["exit_code"] == 0
    rejected = formal_verifiers.verify_formal(tmp_path, "lean4", "theorem probe : True := sorry")
    assert rejected["exit_code"] != 0


def test_z3_treats_source_as_smt_data(monkeypatch, tmp_path):
    monkeypatch.setattr(importlib.util, "find_spec", lambda module: object())
    constraints = "(assert false)"

    def run(argv, cwd, timeout_seconds):
        assert constraints not in " ".join(argv)
        assert (Path(cwd) / "probe.smt2").read_text(encoding="utf8") == constraints
        return {"available": True, "exit_code": 0, "stdout": "unsat", "stderr": ""}

    monkeypatch.setattr(formal_verifiers, "_run", run)
    result = formal_verifiers.verify_formal(tmp_path, "z3", constraints)
    assert result["exit_code"] == 0 and result["stdout"] == "unsat"


def test_latex_compilation_is_staged(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda tool: "pdflatex" if tool == "pdflatex" else None)
    (tmp_path / "main.tex").write_text("Document", encoding="utf8")
    pdf = b"%PDF-1.4\ncompiled\n%%EOF"

    def run(argv, cwd, timeout_seconds):
        assert timeout_seconds == 10 and Path(argv[0]).name == "pdflatex"
        assert "-no-shell-escape" in argv
        assert Path(cwd) != tmp_path
        assert (Path(cwd) / "main.tex").read_text(encoding="utf8") == "Document"
        (Path(cwd) / "main.pdf").write_bytes(pdf)
        return {"available": True, "exit_code": 0, "stdout": "ok", "stderr": ""}

    monkeypatch.setattr(latex_runner, "_run", run)
    result = latex_runner.compile_latex(tmp_path, 10)
    assert result["exit_code"] == 0
    assert (tmp_path / "main.pdf").read_bytes() == pdf

    def empty_build(argv, cwd, timeout_seconds):
        assert not (Path(cwd) / "main.pdf").exists()
        return {"available": True, "exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(latex_runner, "_run", empty_build)
    assert latex_runner.compile_latex(tmp_path)["exit_code"] != 0
    assert (tmp_path / "main.pdf").read_bytes() == pdf


def test_helper_subprocess_environment_and_timeout(monkeypatch, tmp_path):
    monkeypatch.setenv("EXA_API_KEY", "test-secret")
    monkeypatch.setenv("UNRELATED_SECRET", "do-not-pass")
    read_env = "import os; print(os.getenv('EXA_API_KEY'), os.getenv('UNRELATED_SECRET'))"
    result = formal_verifiers._run([sys.executable, "-I", "-c", read_env], tmp_path, 5)
    assert result["exit_code"] == 0 and result["stdout"].strip() == "None None"
    timeout = formal_verifiers._run(
        [sys.executable, "-I", "-c", "import time; time.sleep(30)"], tmp_path, 1
    )
    assert timeout["exit_code"] == 124 and "timeout" in timeout["stderr"]
