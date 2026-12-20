"""Discover available Antigravity models and supported efforts via `agy models`."""

import asyncio
import re
import subprocess
from contextlib import suppress
from typing import get_args

from pydantic import BaseModel, ValidationError

from ..models.manifest import ModelPinSpec, StandardEffort
from . import cli_utils
from .agy_cli import AgyCLI
from .codex_models import CatalogError

STANDARD_EFFORTS: tuple[StandardEffort, ...] = get_args(StandardEffort)
_EFFORT_ORDER = {effort: idx for idx, effort in enumerate(STANDARD_EFFORTS)}
_VARIANT_SUFFIX = re.compile(r"-(low|medium|high|xhigh)$")
_DISPLAY_SUFFIX = re.compile(r"\s*\((low|medium|high|xhigh)\)\s*$", re.IGNORECASE)


class AgyModel(BaseModel):
    model: str
    display_name: str
    is_default: bool = False
    efforts: list[StandardEffort]


def parse_agy_models(output: str) -> list[AgyModel]:
    """Parse `agy models` stdout and group effort variants under their base slug.

    `agy 1.6+` rejects conflicting `--model <base>-low --effort high`, while natively
    accepting `--model <base> --effort <level>` and fixed-budget models without `--effort`.
    """
    grouped: dict[str, dict] = {}
    order: list[str] = []

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = re.split(r"\t+|\s{2,}", line, maxsplit=1)
        slug = parts[0].strip()
        display = parts[1].strip() if len(parts) > 1 and parts[1].strip() else slug

        slug_match = _VARIANT_SUFFIX.search(slug)
        disp_match = _DISPLAY_SUFFIX.search(display)
        if (
            slug_match
            and disp_match
            and slug_match.group(1).lower() == disp_match.group(1).lower()
        ):
            effort = slug_match.group(1).lower()
            base_slug = slug[: slug_match.start()]
            base_display = display[: disp_match.start()].strip() or base_slug
            try:
                pin = ModelPinSpec(backend="agy_cli", model=base_slug)
            except ValidationError:
                continue
            entry = grouped.get(pin.model)
            if entry is None:
                entry = {"model": pin.model, "display_name": base_display, "efforts": []}
                grouped[pin.model] = entry
                order.append(pin.model)
            if effort in _EFFORT_ORDER and effort not in entry["efforts"]:
                entry["efforts"].append(effort)
        else:
            try:
                pin = ModelPinSpec(backend="agy_cli", model=slug)
            except ValidationError:
                continue
            if pin.model not in grouped:
                grouped[pin.model] = {"model": pin.model, "display_name": display, "efforts": []}
                order.append(pin.model)

    models: list[AgyModel] = []
    for key in order:
        item = grouped[key]
        efforts = sorted(item["efforts"], key=lambda e: _EFFORT_ORDER[e])
        models.append(
            AgyModel(
                model=item["model"],
                display_name=item["display_name"],
                is_default=False,
                efforts=efforts,
            )
        )
    return models


async def list_agy_models(cli: AgyCLI, timeout: float = 12) -> list[AgyModel]:
    try:
        command = cli_utils.argv(cli.binary, "models")
        proc = await asyncio.create_subprocess_exec(
            *command,
            env=cli.environment(),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        finally:
            if proc.returncode is None:
                with suppress(Exception):
                    await cli_utils._stop(proc)
        if proc.returncode != 0:
            err = stderr.decode("utf-8", "replace").strip()
            if "login" in err.lower() or "auth" in err.lower():
                raise CatalogError("Antigravity CLI 尚未登录，请先运行 agy login。")
            raise CatalogError("Antigravity CLI 未返回模型列表，请检查登录和后端配置。")
        return parse_agy_models(stdout.decode("utf-8", "replace"))
    except CatalogError:
        raise
    except TimeoutError:
        raise CatalogError("获取模型超时，请检查 Antigravity CLI 连接后重试。") from None
    except FileNotFoundError:
        raise CatalogError("找不到 Antigravity CLI (agy)，请先安装并在系统设置中确认路径。") from None
    except (ValueError, OSError, TypeError):
        raise CatalogError("无法读取 Antigravity 模型列表，请检查 CLI 配置。") from None
