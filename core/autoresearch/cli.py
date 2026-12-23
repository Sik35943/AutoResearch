"""Local web workbench and capsule lifecycle commands."""

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path


def _parser() -> argparse.ArgumentParser:
    from autoresearch.models.manifest import CODEX_EFFORTS

    parser = argparse.ArgumentParser(prog="autoresearch")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="Start the local web workbench")
    serve.add_argument("--port", type=int, default=8420)
    serve.add_argument("--no-browser", action="store_true")
    commands.add_parser("doctor", help="Report local configuration and available tools")

    new = commands.add_parser("new", help="Create and register an isolated research capsule")
    new.add_argument("name", help="Project name, optionally ending in .arproj")
    new.add_argument("--workspace", type=Path, help="Defaults to the machine workspace")
    new.add_argument("--statement", required=True)
    new.add_argument("--title")
    new.add_argument(
        "--criterion", action="append", default=[], help="Repeat for each success criterion"
    )
    new.add_argument("--backend", choices=("codex_cli", "agy_cli", "http_api"), default="codex_cli")
    new.add_argument("--model", required=True, help="Exact model ID")
    new.add_argument("--reasoning-effort", choices=CODEX_EFFORTS)
    new.add_argument("--max-iterations", type=int)
    new.add_argument("--max-wall-hours", type=float)
    new.add_argument("--reserve-percent", type=int, default=10)
    new.add_argument("--no-exa", action="store_true", help="Disable online literature lookup")
    new.add_argument(
        "--architecture",
        choices=("v2_hierarchical", "v2_planner", "v1_legacy"),
        default="v2_hierarchical",
        help="Orchestration architecture mode",
    )

    migrate = commands.add_parser(
        "migrate", help="Create a verified backup and upgrade a V1 capsule to V2"
    )
    migrate.add_argument("project", type=Path, help="Path to an existing .arproj directory")
    migrate.add_argument(
        "--mode",
        choices=("v2_hierarchical", "v2_planner"),
        default="v2_hierarchical",
        help="Target V2 orchestration mode",
    )
    migrate.add_argument("--backup", type=Path, help="Optional output path for the V1 backup ZIP")

    for command, description in (
        ("run", "Run a capsule in the foreground"),
        ("pause", "Request pause after the current atomic step"),
        ("resume", "Resume the same pinned model from a checkpoint"),
        ("pack", "Write a portable ZIP beside the capsule or at --output"),
    ):
        sub = commands.add_parser(command, help=description)
        sub.add_argument("project", type=Path, help="Path to an existing .arproj directory")
        if command == "pack":
            sub.add_argument("-o", "--output", type=Path)
    return parser


def _serve(port: int, no_browser: bool) -> None:
    import socket
    import threading
    import webbrowser

    import uvicorn

    from autoresearch.server.app import create_app

    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    host = "127.0.0.1"
    app = create_app()
    stopped = threading.Event()

    def launch_when_ready():
        while not stopped.wait(0.1):
            try:
                with socket.create_connection((host, port), timeout=0.5):
                    pass
            except OSError:
                continue
            if not stopped.is_set():
                webbrowser.open(f"http://{host}:{port}")
            break

    if not no_browser:
        threading.Thread(target=launch_when_ready, daemon=True).start()
    try:
        uvicorn.run(app, host=host, port=port)
    finally:
        stopped.set()


def _new(args: argparse.Namespace) -> Path:
    from autoresearch.config import load_config, register_project
    from autoresearch.models.manifest import Manifest
    from autoresearch.storage.capsule import create_capsule, resolve_uri

    name = args.name.removesuffix(".arproj")
    if not name.strip() or name in {".", ".."} or any(c in name for c in "/\\:"):
        raise ValueError("use a project name and specify its directory with --workspace")
    manifest = Manifest(
        name=name,
        problem={
            "title": args.title or name,
            "statement": args.statement,
            "success_criteria": args.criterion,
        },
        model_policy={
            "default": {
                "backend": args.backend,
                "model": args.model,
                "reasoning_effort": args.reasoning_effort,
            }
        },
        execution={
            "max_iterations": args.max_iterations,
            "max_wall_hours": args.max_wall_hours,
            "codex_reserve_percent": args.reserve_percent,
            "agy_reserve_percent": args.reserve_percent,
            "enabled_tools": {"exa_search": not args.no_exa},
            "architecture": {"mode": args.architecture},
        },
        schema_version=1 if args.architecture == "v1_legacy" else 2,
    )
    workspace = args.workspace or load_config().default_workspace_dir
    target = resolve_uri(workspace.expanduser(), f"capsule://{name}.arproj")
    root = create_capsule(target, manifest)
    register_project(root)
    return root


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "serve":
        _serve(args.port, args.no_browser)
    elif args.command == "doctor":
        from autoresearch.config import doctor

        print(json.dumps(asyncio.run(doctor()), indent=2, ensure_ascii=False))
    elif args.command == "new":
        print(_new(args))
    elif args.command == "migrate":
        from autoresearch.storage.migrations import backup_and_upgrade_capsule

        root = args.project.expanduser().resolve()
        report = backup_and_upgrade_capsule(root, target_mode=args.mode, backup_path=args.backup)
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        from autoresearch.storage.capsule import open_capsule, pack_capsule

        root = args.project.expanduser().resolve()
        open_capsule(root)
        if args.command == "pack":
            output = args.output.expanduser() if args.output else root.with_suffix(".arproj.zip")
            print(pack_capsule(root, output))
            return 0
        from autoresearch.engine.runner import Runner

        runner = Runner(root)
        if args.command == "pause":
            report = runner.pause()
        elif args.command == "resume":
            report = asyncio.run(runner.resume())
        else:
            report = asyncio.run(runner.run())
        print(json.dumps(report, indent=2, ensure_ascii=False))
        if report["status"] == "PAUSED_ON_ERROR":
            return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--sandbox-child"]:
        # A frozen sidecar re-enters its own executable for the isolated worker.
        from autoresearch.tools._sandbox_worker import run

        if len(args) != 2 or not args[1].isdecimal() or int(args[1]) == 0:
            return 2
        run(int(args[1]))
        return 0

    import yaml
    from pydantic import ValidationError

    parsed = _parser().parse_args(args)
    try:
        return _dispatch(parsed)
    except KeyboardInterrupt:
        return 130
    except ValidationError as exc:
        for error in exc.errors(include_input=False):
            print(".".join(map(str, error["loc"])), error["msg"], file=sys.stderr)
    except yaml.YAMLError:
        print("Invalid YAML in the machine configuration or capsule.", file=sys.stderr)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"autoresearch: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
