"""Compile a manuscript written by the agent, without generating TeX content."""

import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from ..storage.db import atomic_write
from .formal_verifiers import _run, _unavailable
from .latex_setup import managed_latex


def _latex_executable() -> tuple[str, str] | None:
    for name in ("tectonic", "xelatex", "pdflatex"):
        if path := shutil.which(name):
            return name, path
    if managed := managed_latex():
        return "tectonic", managed
    return None


def detect_latex() -> str | None:
    found = _latex_executable()
    return found[0] if found else None


def compile_latex(workdir: Path, timeout_seconds: int = 120) -> dict:
    found = _latex_executable()
    if not found:
        return _unavailable("LaTeX")
    engine, executable = found
    flags = (
        ["--untrusted"]
        if engine == "tectonic"
        else ["-no-shell-escape", "-halt-on-error", "-interaction=nonstopmode"]
    )
    with TemporaryDirectory() as directory:
        cwd = Path(directory)
        # Copy source and figures, excluding generated compiler state. A stale
        # main.pdf in the manuscript must never turn an empty build into success.
        for file in workdir.rglob("*"):
            if file.is_symlink() or file.is_junction():
                raise ValueError("linked manuscript input")
            if not file.is_file() or file.name.lower() == "main.pdf":
                continue
            if file.stat().st_nlink != 1 or not file.resolve().is_relative_to(workdir.resolve()):
                raise ValueError("linked manuscript input")
            if file.suffix.lower() not in {
                ".tex",
                ".bib",
                ".bbl",
                ".sty",
                ".cls",
                ".bst",
                ".png",
                ".jpg",
                ".jpeg",
                ".eps",
                ".pdf",
                ".csv",
                ".dat",
            }:
                continue
            destination = cwd / file.relative_to(workdir)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, destination)
        if not (cwd / "main.tex").exists():
            raise ValueError("missing main.tex")
        result = _run([executable, *flags, "main.tex"], cwd, timeout_seconds)
        pdf = cwd / "main.pdf"
        if result["exit_code"] == 0:
            if pdf.is_file() and not pdf.is_symlink() and pdf.stat().st_nlink == 1:
                data = pdf.read_bytes()
                if data.startswith(b"%PDF-"):
                    atomic_write(workdir / "main.pdf", data)
                    return result
            result.update(exit_code=1, stderr="No valid main.pdf was produced")
        return result
