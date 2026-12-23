"""Build a native Tauri sidecar on its target host after building web/dist."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
BINARIES = ROOT / "desktop" / "src-tauri" / "binaries"


def host_triple() -> str:
    rust = subprocess.check_output(["rustc", "-vV"], text=True)
    return next(
        line.removeprefix("host: ") for line in rust.splitlines() if line.startswith("host: ")
    )


def build(triple: str | None = None) -> Path:
    if not (ROOT / "web/dist/index.html").is_file():
        raise SystemExit("Build the workbench first with pnpm --dir web build")
    name = f"autoresearch-server-{triple or host_triple()}"
    target = BINARIES / (name + (".exe" if sys.platform == "win32" else ""))
    BINARIES.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="ar-freeze-") as temp:
        command = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onefile",
            "--noconfirm",
            "--noupx",
            "--name",
            name,
            "--distpath",
            str(BINARIES),
            "--workpath",
            temp,
            "--specpath",
            temp,
            "--paths",
            str(ROOT / "core"),
        ]
        for package in ("autoresearch", "uvicorn", "websockets"):
            command.extend(["--collect-submodules", package])
        for source, destination in (
            ("web/dist", "web/dist"),
            ("core/autoresearch/storage/schema.sql", "autoresearch/storage"),
            ("core/autoresearch/storage/schema_v2.sql", "autoresearch/storage"),
            ("core/autoresearch/tools/_sandbox_worker.py", "autoresearch/tools"),
        ):
            command.extend(["--add-data", f"{ROOT / source}{os.pathsep}{destination}"])
        # Probe scripts are dynamic and therefore invisible to import analysis.
        for module in ("sympy", "mpmath", "numpy", "scipy", "matplotlib"):
            command.extend(["--collect-all", module])
        command.append(str(ROOT / "core/autoresearch/cli.py"))
        subprocess.run(command, cwd=ROOT, check=True)
        machine = Path(temp) / "machine"
        env = {**os.environ, "AUTORESEARCH_HOME": str(machine)}
        if sys.platform == "win32":
            import win32crypt

            app_data = Path(temp) / "local-app-data"
            env["LOCALAPPDATA"] = str(app_data)
            env.pop("EXA_API_KEY", None)
            key_file = app_data / "ExaMCP" / "key.dpapi"
            key_file.parent.mkdir(parents=True)
            fixture = "offline-exa-build-check".encode("utf-16-le")
            key_file.write_text(
                win32crypt.CryptProtectData(fixture, None, None, None, None, 1).hex(),
                encoding="ascii",
            )
        report = subprocess.check_output([str(target), "doctor"], cwd=temp, env=env, timeout=120)
        tools = json.loads(report)["tools"]
        if not tools["python_sandbox"]:
            raise RuntimeError("Frozen backend has no scientific sandbox")
        if sys.platform == "win32" and (not tools["exa"] or tools["exa_source"] != "exa_mcp"):
            raise RuntimeError("Frozen backend cannot read the Windows Exa MCP credential")
        subprocess.run(
            [
                str(target),
                "new",
                "smoke",
                "--workspace",
                temp,
                "--statement",
                "Check packaged SQLite schema",
                "--model",
                "offline-build-check",
                "--no-exa",
            ],
            cwd=temp,
            env=env,
            check=True,
            timeout=120,
        )
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the PyInstaller Tauri sidecar")
    parser.add_argument("--triple", help="Override Rust target triple (defaults to rustc -vV)")
    print(build(parser.parse_args().triple))
