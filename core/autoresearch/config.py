"""Machine-local preferences. Credentials are referenced by environment variable name."""

import os
import platform
from pathlib import Path
from typing import Annotated, Literal

import yaml
from filelock import FileLock
from pydantic import Field, field_validator

from .models.common import Record
from .storage.db import atomic_write, utcnow

DEFAULT_EXA_ENV = "EXA_API_KEY"

EnvName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]


class CLIConfig(Record):
    binary: str = Field(min_length=1)
    auth_mode: Literal["subscription", "api_key"] = "subscription"


class HTTPConfig(Record):
    base_url: str = ""
    api_key_env: EnvName = "OPENAI_API_KEY"
    protocol: Literal["openai", "gemini"] = "openai"

    @field_validator("base_url")
    @classmethod
    def no_credentials(cls, value):
        from urllib.parse import urlsplit

        url = urlsplit(value)
        if value and (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise ValueError("Use a base URL without credentials, parameters or fragments")
        return value


class Backends(Record):
    codex_cli: CLIConfig = Field(default_factory=lambda: CLIConfig(binary="codex"))
    agy_cli: CLIConfig = Field(default_factory=lambda: CLIConfig(binary="agy"))
    http_api: HTTPConfig = Field(default_factory=HTTPConfig)


class ToolConfig(Record):
    exa_api_key_env: EnvName = DEFAULT_EXA_ENV
    sandbox_mode: Literal["local_venv", "docker"] = "local_venv"
    docker_image: str = Field(
        default="autoresearch-sandbox:latest", pattern=r"^[a-zA-Z0-9][A-Za-z0-9_./:@-]*$"
    )
    max_parallel_workers: int = Field(
        default_factory=lambda: max(1, min(2, (os.cpu_count() or 1) // 2)), ge=1, le=128
    )
    machine_budget_caps: dict[str, float] = Field(default_factory=dict)


class RecentProject(Record):
    path: Path
    last_opened_at: str


class MachineConfig(Record):
    schema_version: Literal[1] = 1
    default_workspace_dir: Path = Field(default_factory=lambda: Path.home() / "ResearchVaults")
    recent_projects: list[RecentProject] = Field(default_factory=list)
    backends: Backends = Field(default_factory=Backends)
    tools: ToolConfig = Field(default_factory=ToolConfig)

    @field_validator("default_workspace_dir")
    @classmethod
    def workspace(cls, path):
        path = path.expanduser().resolve()
        if any(p.suffix == ".arproj" for p in (path, *path.parents)):
            raise ValueError("Select a workspace outside all capsules")
        return path


def config_path() -> Path:
    return Path(os.environ.get("AUTORESEARCH_HOME", Path.home() / ".autoresearch")) / "machine.yaml"


def load_config(path: Path | None = None) -> MachineConfig:
    path = path or config_path()
    return (
        MachineConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf8")))
        if path.exists()
        else MachineConfig()
    )


def _write(config: MachineConfig, path: Path):
    if any(p.suffix == ".arproj" for p in path.resolve().parents):
        raise ValueError("machine configuration must stay outside capsules")
    atomic_write(
        path,
        yaml.safe_dump(
            config.model_dump(mode="json"), allow_unicode=True, sort_keys=False
        ).encode(),
    )


def save_config(config: MachineConfig, path: Path | None = None):
    path = path or config_path()
    with FileLock(str(path) + ".lock"):
        _write(config, path)


def register_project(root: Path, path: Path | None = None):
    path = path or config_path()
    with FileLock(str(path) + ".lock"):
        config = load_config(path)
        recent = RecentProject(path=root.resolve(), last_opened_at=utcnow())
        config.recent_projects = [recent] + [
            r for r in config.recent_projects if r.path != recent.path
        ]
        _write(config, path)


async def doctor(config: MachineConfig | None = None):
    from .backends.registry import probe_backends
    from .tools.registry import tool_manifest

    config = config or load_config()
    return {
        "os": platform.platform(),
        "cpu": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "gpu": gpu_summary(),
        "backends": await probe_backends(config),
        "tools": tool_manifest(config),
    }


def gpu_summary() -> str:
    import shutil
    import subprocess
    from contextlib import suppress

    if command := shutil.which("nvidia-smi"):
        with suppress(OSError, subprocess.SubprocessError):
            output = subprocess.run(
                [command, "--query-gpu=name", "--format=csv,noheader"],
                timeout=2,
                capture_output=True,
                text=True,
                errors="replace",
                check=True,
            )
            return output.stdout.strip()
    return "Undetected"
