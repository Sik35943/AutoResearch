"""Exercise the manuscript boundary with deterministic agent and compiler responses."""

import json
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autoresearch.backends.base import BackendError, BackendErrorKind
from autoresearch.backends.mock import MockBackend
from autoresearch.config import MachineConfig
from autoresearch.engine import manuscript
from autoresearch.engine.prompts import Context
from autoresearch.models.blackboard import BlackboardCard
from autoresearch.models.manifest import ModelPolicy
from autoresearch.storage.blackboard_fs import save_card
from autoresearch.storage.blobs import put_blob
from autoresearch.storage.capsule import resolve_uri
from autoresearch.storage.db import connect, transaction
from autoresearch.storage.references import scan_references


@pytest.fixture
def ctx(capsule, manifest):
    with closing(connect(capsule)) as db:
        yield SimpleNamespace(root=capsule, db=db, manifest=manifest, config=MachineConfig())


@pytest.mark.parametrize("backend", ["codex_cli", "http_api"])
async def test_only_agent_supplies_source_without_compiler(ctx, monkeypatch, backend):
    ctx.manifest.model_policy = ModelPolicy(default={"backend": backend, "model": "author"})
    monkeypatch.setattr(manuscript, "detect_latex", lambda: None)
    monkeypatch.setattr(manuscript, "compile_latex", lambda *_a, **_kw: pytest.fail("no compiler"))
    with transaction(ctx.db):
        for tier, name, statement in [
            ("L1", "L1-001", "private conjecture"),
            ("L_NEG", "NEG-001", "obstruction boundary"),
        ]:
            save_card(
                ctx.root,
                ctx.db,
                BlackboardCard(
                    id=name,
                    tier=tier,
                    title=name,
                    statement=statement,
                    card_type="observation",
                    provenance_backend=backend,
                    provenance_model="author",
                ),
            )

    source = r"\section{Model-generated title} Consider $f:\mathbb{R}\to\mathbb{R}$."

    async def respond(role, data, schema, workdir, branch_id=None):
        assert role == "manuscript" and branch_id is None
        assert workdir.parent == ctx.root / "artifacts"
        assert workdir.name.startswith("manuscript_")
        assert "private conjecture" not in str(data)
        assert not list(workdir.rglob("L1-001.md"))
        assert "obstruction boundary" in str(data)
        if backend == "codex_cli":
            (workdir / "main.tex").write_text(source, encoding="utf8")
            return schema(main_tex=None)
        return schema(main_tex=source)

    ctx.ask = AsyncMock(side_effect=respond)
    result = await manuscript.write_manuscript(ctx)
    ctx.ask.assert_awaited_once()
    assert result["compiled"] is False and result["pdf_uri"] is None
    assert result["tex_uri"].startswith("capsule://artifacts/manuscript_")
    assert resolve_uri(ctx.root, result["tex_uri"]).read_text(encoding="utf8") == source


async def test_compiler_feedback_returns_to_same_author(ctx, monkeypatch):
    monkeypatch.setattr(manuscript, "detect_latex", lambda: "tectonic")
    calls = []

    def compile_source(workdir, timeout_seconds=120):
        source = (workdir / "main.tex").read_text(encoding="utf8")
        calls.append(source)
        if source == "initial":
            return {"available": True, "exit_code": 1, "stdout": "", "stderr": "bad control word"}
        assert source == "corrected"
        (workdir / "main.pdf").write_bytes(b"%PDF-1.7")
        return {"available": True, "exit_code": 0, "stdout": "", "stderr": ""}

    async def author(role, data, schema, workdir, branch_id=None):
        assert role == "manuscript"
        if not calls:
            return schema(main_tex="initial")
        assert "bad control word" in str(data)
        return schema(main_tex="corrected")

    ctx.ask = author
    monkeypatch.setattr(manuscript, "compile_latex", compile_source)
    result = await manuscript.write_manuscript(ctx)
    assert calls == ["initial", "corrected"]
    assert result["compiled"] and result["compiler"] == "tectonic"
    assert resolve_uri(ctx.root, result["pdf_uri"]).read_bytes() == b"%PDF-1.7"
    assert resolve_uri(ctx.root, result["tex_uri"]).read_bytes() == b"corrected"


async def test_author_rate_limit_bubbles_without_retry(ctx, monkeypatch):
    monkeypatch.setattr(manuscript, "detect_latex", lambda: None)
    error = BackendError(BackendErrorKind.RATE_LIMITED, "429", "codex_cli", "pinned-1")
    ctx.ask = AsyncMock(side_effect=error)
    with pytest.raises(BackendError) as failure:
        await manuscript.write_manuscript(ctx)
    assert failure.value is error
    ctx.ask.assert_awaited_once()


async def test_disabled_compiler_leaves_source_only(ctx, monkeypatch):
    ctx.manifest.execution.enabled_tools.latex_compile = False
    monkeypatch.setattr(manuscript, "detect_latex", lambda: "pdflatex")
    monkeypatch.setattr(manuscript, "compile_latex", lambda *_a, **_kw: pytest.fail("disabled"))

    async def author(role, data, schema, workdir, branch_id=None):
        return schema(main_tex="source only")

    ctx.ask = author
    result = await manuscript.write_manuscript(ctx)
    assert not result["compiled"] and result["pdf_uri"] is None
    assert resolve_uri(ctx.root, result["tex_uri"]).read_bytes() == b"source only"


async def test_repeated_bad_revision_never_reports_stale_pdf(ctx, monkeypatch):
    monkeypatch.setattr(manuscript, "detect_latex", lambda: "pdflatex")
    monkeypatch.setattr(
        manuscript,
        "compile_latex",
        lambda *_a, **_kw: {
            "available": True,
            "exit_code": 1,
            "stdout": "",
            "stderr": "compiler error",
        },
    )
    revisions = iter(["unchanged", "unchanged"])

    async def author(role, data, schema, workdir, branch_id=None):
        (workdir / "main.pdf").write_bytes(b"%PDF-stale")
        return schema(main_tex=next(revisions))

    ctx.ask = author
    result = await manuscript.write_manuscript(ctx)
    assert not result["compiled"] and result["pdf_uri"] is None
    tex = resolve_uri(ctx.root, result["tex_uri"])
    assert tex.read_bytes() == b"unchanged"
    assert not tex.with_suffix(".pdf").exists()


async def test_context_uses_author_pin_and_isolated_figures(ctx):
    ctx.manifest.execution.enabled_tools.latex_compile = False
    author = {"backend": "http_api", "model": "pinned-author", "reasoning_effort": "high"}
    ctx.manifest.model_policy = ModelPolicy(
        default=ctx.manifest.model_policy.default, role_overrides={"manuscript": author}
    )
    (ctx.root / "references" / "paper.md").write_text("Source", encoding="utf8")
    with transaction(ctx.db):
        scan_references(ctx.root, ctx.db)
        plot = put_blob(ctx.root, ctx.db, "counterexample.png", b"plot", caption="Obstruction")
        private = put_blob(ctx.root, ctx.db, "draft.png", b"draft")
        save_card(
            ctx.root,
            ctx.db,
            BlackboardCard(
                id="NEG-001",
                tier="L_NEG",
                title="Obstruction",
                statement="Contradiction on the boundary",
                card_type="counterexample",
                artifact_blob_uris=[plot["blob_uri"]],
                provenance_backend="codex_cli",
                provenance_model="explorer",
            ),
        )
    backend = MockBackend([{"main_tex": "Paper with a figure"}])
    context = Context(ctx.root, ctx.db, ctx.manifest, ctx.config, backend)
    await manuscript.write_manuscript(context)
    ((pin, req),) = backend.calls
    assert pin.model_dump() == author
    assert req.role == "manuscript" and req.sandbox_mode == "workspace-write"
    data = json.loads(req.prompt)
    assert data["references"][0]["file_uri"] == "capsule://references/paper.md"
    (figure,) = data["figures"]
    assert figure["caption"] == "Obstruction" and private["blob_uri"] not in req.prompt
    copy = req.workdir / figure["include_as"]
    original = resolve_uri(ctx.root, plot["blob_uri"])
    assert copy.read_bytes() == original.read_bytes()
    assert not copy.samefile(original)


@pytest.mark.parametrize("leak", ["credential", "absolute_path"])
async def test_sensitive_source_rejected_without_echo(ctx, monkeypatch, leak):
    ctx.manifest.execution.enabled_tools.latex_compile = False
    monkeypatch.setenv("OPENAI_API_KEY", "never-publish-123")
    raw = "never-publish-123" if leak == "credential" else str(ctx.root / "manifest.yaml")
    backend = MockBackend([{"main_tex": "Body " + raw}])
    context = Context(ctx.root, ctx.db, ctx.manifest, ctx.config, backend)
    with pytest.raises(BackendError) as failure:
        await manuscript.write_manuscript(context)
    assert failure.value.kind == BackendErrorKind.SCHEMA_VIOLATION
    assert raw not in str(failure.value) + failure.value.stderr
    assert not list((ctx.root / "artifacts").rglob("main.tex"))
