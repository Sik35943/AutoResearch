"""Fresh, ephemeral Codex CLI sessions. Prompts never enter the command line."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import cli_utils
from .base import (
    AgentInvocation,
    AgentResult,
    BackendError,
    BackendErrorKind,
    ModelPinSpec,
    check_pin,
    parse_result,
)


def _strict_schema(schema: dict) -> dict:
    """Codex structured outputs require closed objects and exhaustive required lists."""
    result = dict(schema)
    result.pop("default", None)
    for key in ("properties", "$defs", "definitions"):
        if key in schema:
            result[key] = {k: _strict_schema(v) for k, v in schema[key].items()}
    for key in ("anyOf", "allOf", "oneOf", "prefixItems"):
        if key in schema:
            result[key] = [_strict_schema(v) for v in schema[key]]
    if "items" in schema:
        result["items"] = _strict_schema(schema["items"])
    if schema.get("type") == "object" or "properties" in schema:
        if schema.get("additionalProperties"):
            raise ValueError("Codex cannot enforce an open-ended object schema")
        result["additionalProperties"] = False
        result["required"] = list(schema.get("properties", {}))
    return result


class CodexCLI:
    def __init__(self, binary: str = "codex", auth_mode: str = "subscription"):
        self.binary = binary
        self.auth_mode = auth_mode

    def environment(self) -> dict[str, str]:
        return cli_utils.environment(self.auth_mode, "OPENAI_API_KEY", "CODEX_API_KEY")

    async def check_health(self) -> dict:
        ok, output = await cli_utils.probe(self.binary, "--version", self.environment())
        return {"available": ok, "version": output if ok else None, "detail": output[:500]}

    def build_command(
        self,
        spec: ModelPinSpec,
        req: AgentInvocation,
        output_path: Path,
        schema_path: Path | None = None,
    ) -> list[str]:
        check_pin(spec, "codex_cli")
        args = ["exec", "-m", spec.model]
        if spec.reasoning_effort:
            args.extend(["-c", f"model_reasoning_effort={spec.reasoning_effort}"])
        args.extend(
            [
                "-s",
                req.sandbox_mode,
                "-C",
                str(req.workdir),
                "--ephemeral",
                "--skip-git-repo-check",
                "--json",
            ]
        )
        if schema_path is not None:
            args.extend(["--output-schema", str(schema_path)])
        for image in req.attached_images:
            args.extend(["-i", str(image)])
        try:
            return cli_utils.argv(self.binary, *args, "-o", str(output_path), "-")
        except (OSError, ValueError) as exc:
            raise BackendError(
                BackendErrorKind.SUBPROCESS_FAILED, str(exc), spec.backend, spec.model
            ) from exc

    async def invoke(
        self, spec: ModelPinSpec, req: AgentInvocation, on_stream: cli_utils.Stream | None = None
    ) -> AgentResult:
        check_pin(spec, "codex_cli")
        with TemporaryDirectory(prefix="ar-codex-") as tmp:
            last = Path(tmp) / "last.txt"
            schema = None
            if req.output_schema is not None:
                schema = Path(tmp) / "schema.json"
                try:
                    strict = _strict_schema(req.output_schema)
                except ValueError as exc:
                    raise BackendError(
                        BackendErrorKind.SCHEMA_VIOLATION, str(exc), spec.backend, spec.model
                    ) from exc
                schema.write_text(json.dumps(strict), encoding="utf8")
            command = self.build_command(spec, req, last, schema)
            _, events, elapsed = await cli_utils.execute(
                command,
                self.environment(),
                spec,
                req,
                req.system_prompt + "\n\n" + req.prompt,
                on_stream,
            )
            if not last.is_file() or last.is_symlink() or last.stat().st_nlink > 1:
                raise BackendError(
                    BackendErrorKind.SCHEMA_VIOLATION,
                    "Missing Codex final message",
                    spec.backend,
                    spec.model,
                )
            raw = last.read_text(encoding="utf8")
            return parse_result(spec, req, raw, elapsed, events)
