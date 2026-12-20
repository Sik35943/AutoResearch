"""Optional proof probes. A successful probe is evidence, never a promotion."""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

import psutil

from ..storage.capsule import portable_text
from .lean_setup import managed_lean
from .z3_setup import managed_z3


def _lean() -> list[str]:
    if managed := managed_lean():
        return managed
    if lean := shutil.which("lean"):
        return [lean]
    if lake := shutil.which("lake"):
        return [lake, "env", "lean"]
    return []


def _z3() -> list[str]:
    if managed := managed_z3():
        return managed
    if not getattr(sys, "frozen", False) and importlib.util.find_spec("z3") is not None:
        return [sys.executable, "-I"]
    return []


def formal_capabilities() -> dict[str, bool]:
    return {"lean4": bool(_lean()), "z3": bool(_z3())}


def _unavailable(tool: str) -> dict:
    return {"available": False, "exit_code": None, "stdout": "", "stderr": f"{tool} unavailable"}


def _run(argv: list[str], cwd: Path, timeout_seconds: int) -> dict:
    """Run a compiler in a temporary work area, without agent credentials."""
    if timeout_seconds <= 0:
        raise ValueError("positive timeout required")
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "ELAN_HOME"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update({k: str(cwd) for k in ("HOME", "USERPROFILE", "TMP", "TEMP", "TMPDIR")})
    env.update(openin_any="p", openout_any="p", shell_escape="f", TECTONIC_UNTRUSTED_MODE="1")
    if Path(argv[0]).stem.lower() in ("lean", "lake"):
        # Elan shims need access to the installed toolchain after HOME changes.
        env.setdefault("ELAN_HOME", str(Path.home() / ".elan"))
    if Path(argv[0]).stem.lower() == "tectonic":
        # Preserve the host cache directory so Tectonic reuses downloaded TeX bundles.
        for cache_key in ("LOCALAPPDATA", "XDG_CACHE_HOME"):
            if cache_key in os.environ:
                env[cache_key] = os.environ[cache_key]

    def tail(stream):
        stream.seek(max(stream.tell() - 16384, 0))
        return portable_text(stream.read().decode("utf8", errors="replace"), cwd)

    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        try:
            process = subprocess.Popen(
                argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr
            )
        except OSError:
            return _unavailable(Path(argv[0]).stem)
        with process:
            try:
                code = process.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                try:
                    children = psutil.Process(process.pid).children(recursive=True)
                except psutil.Error:
                    children = []
                process.kill()
                for child in children:
                    try:
                        child.kill()
                    except psutil.Error:
                        pass
                process.wait()
                return {
                    "available": True,
                    "exit_code": 124,
                    "stdout": tail(stdout),
                    "stderr": "timeout\n" + tail(stderr),
                }
        return {
            "available": True,
            "exit_code": code,
            "stdout": tail(stdout),
            "stderr": tail(stderr),
        }


# Interpret data as SMT-LIB2, never as agent-supplied Python code. The query
# describes a counterexample, so only unsatisfiability counts as success.
_Z3_DRIVER = """
import z3
solver = z3.Solver()
solver.from_file("probe.smt2")
result = solver.check()
print(result)
if result == z3.sat:
    print(solver.model())
raise SystemExit(0 if result == z3.unsat else 1)
"""


def verify_formal(workdir: Path, tool: str, source: str, timeout_seconds: int = 120) -> dict:
    """Check standalone Lean proofs or SMT-LIB2 counterexample constraints."""
    if tool not in ("lean4", "z3"):
        raise ValueError("expected lean4 or z3")
    command = _lean() if tool == "lean4" else _z3()
    if not command:
        return _unavailable(tool)
    with TemporaryDirectory() as directory:
        cwd = Path(directory)
        if tool == "lean4":
            if not re.search(r"\b(theorem|lemma|example)\b", source) or re.search(
                r"\b(sorry|admit|axiom|unsafe|run_cmd|run_meta|initialize|elab|macro)\b|#eval",
                source,
            ):
                return {
                    "available": True,
                    "exit_code": 1,
                    "stdout": "",
                    "stderr": "Provide a standalone Lean theorem without holes or commands",
                }
            (cwd / "Probe.lean").write_text(source, encoding="utf8")
            argv = [*command, "-DwarningAsError=true", "Probe.lean"]
        else:
            (cwd / "probe.smt2").write_text(source, encoding="utf8")
            argv = [*command, "-c", _Z3_DRIVER]
        return _run(argv, cwd, timeout_seconds)
