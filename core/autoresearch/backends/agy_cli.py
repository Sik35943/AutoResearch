"""Antigravity CLI adapter aligned with agy v1.6+ stream-json and --effort flags."""

import json
import re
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


def _extract_payload(envelope: dict, structured_requested: bool) -> str:
    body = envelope.get("response", envelope.get("result", envelope))
    if structured_requested:
        for key in ("structured_output", "structuredOutput"):
            if envelope.get(key) is not None:
                body = envelope[key]
                break
        if isinstance(body, str):
            body = body.strip().lstrip("\ufeff").strip()
            fenced = re.fullmatch(
                r"```(?:json)?\s*\n(.*?)\n\s*```", body, re.DOTALL | re.IGNORECASE
            )
            if fenced:
                body = fenced[1].strip()
    return body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)


class AgyCLI:
    supports_native = True

    def __init__(self, binary: str = "agy", auth_mode: str = "subscription"):
        self.binary = binary
        self.auth_mode = auth_mode

    def environment(self) -> dict[str, str]:
        return cli_utils.environment(
            self.auth_mode, "GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_API_KEY"
        )

    async def check_health(self) -> dict:
        env = self.environment()
        ok, output = await cli_utils.probe(self.binary, "--help", env)
        flags = set(re.findall(r"--[a-z][a-z0-9-]*", output)) if ok else set()
        missing = {"--model", "--sandbox", "--output-format"} - flags
        available = ok and not missing
        effort_flag = (
            "--effort"
            if "--effort" in flags
            else ("--reasoning-effort" if "--reasoning-effort" in flags else None)
        )
        version = None
        if available:
            ver_ok, ver_out = await cli_utils.probe(self.binary, "--version", env)
            if ver_ok and ver_out:
                version = ver_out.splitlines()[0].strip()[:64]
            detail = "Available"
        elif ok:
            detail = "Missing " + ", ".join(sorted(missing))
        else:
            detail = output[:500] or "agy unavailable"
        return {
            "available": available,
            "version": version,
            "supports_model": "--model" in flags,
            "supports_reasoning_effort": effort_flag is not None,
            "effort_flag": effort_flag,
            "supports_stream_input": "--input-format" in flags,
            "supports_json_schema": "--json-schema" in flags,
            "supports_disable_slash": "--disable-slash-commands" in flags,
            "detail": detail,
        }

    def build_command(
        self,
        spec: ModelPinSpec,
        health: dict,
        schema_path: Path | None = None,
        req: AgentInvocation | None = None,
    ) -> list[str]:
        check_pin(spec, "agy_cli")
        if health.get("supports_stream_input"):
            args = [
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--sandbox",
            ]
            if health.get("supports_disable_slash") and not (req and req.native):
                args.append("--disable-slash-commands")
        else:
            args = ["-p", "-", "--output-format", "json", "--sandbox"]
        args.extend(["--model", spec.model])
        if req and req.session_id:
            args.extend(["--conversation", str(req.session_id)])
        if spec.reasoning_effort:
            effort_flag = health.get("effort_flag") or "--effort"
            args.extend([effort_flag, spec.reasoning_effort])
        if schema_path is not None and health.get("supports_json_schema"):
            args.extend(["--json-schema", str(schema_path)])
        try:
            return cli_utils.argv(self.binary, *args)
        except (OSError, ValueError) as exc:
            raise BackendError(
                BackendErrorKind.SUBPROCESS_FAILED, str(exc), spec.backend, spec.model
            ) from exc

    async def invoke(
        self, spec: ModelPinSpec, req: AgentInvocation, on_stream: cli_utils.Stream | None = None
    ) -> AgentResult:
        check_pin(spec, "agy_cli")
        health = await self.check_health()
        if not health["available"] or (
            spec.reasoning_effort and not health["supports_reasoning_effort"]
        ):
            raise BackendError(
                BackendErrorKind.MODEL_UNAVAILABLE,
                health["detail"] if not health["available"] else "agy lacks --effort",
                spec.backend,
                spec.model,
            )
        stream_mode = bool(health.get("supports_stream_input"))
        use_schema_flag = req.output_schema is not None and bool(health.get("supports_json_schema"))
        prompt = req.system_prompt + "\n\n" + req.prompt
        if req.output_schema is not None:
            prompt += (
                "\nReturn exactly one JSON object, without prose or markdown fences. Follow this schema:\n"
                + json.dumps(req.output_schema)
            )
        stdin_payload = (
            json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
            if stream_mode
            else prompt
        )
        with TemporaryDirectory(prefix="ar-agy-") as tmp:
            schema_path = None
            if use_schema_flag and req.output_schema is not None:
                schema_path = Path(tmp) / "schema.json"
                schema_path.write_text(
                    json.dumps(req.output_schema, ensure_ascii=False), encoding="utf-8"
                )
            command = self.build_command(spec, health, schema_path, req)
            raw, events, elapsed = await cli_utils.execute(
                command,
                self.environment(),
                spec,
                req,
                stdin_payload,
                on_stream,
            )

        if stream_mode:
            result_envelope = None
            for ev in reversed(events):
                if ev.get("event") == "result" and isinstance(ev.get("result"), dict):
                    result_envelope = ev["result"]
                    break
            if result_envelope is None:
                raise BackendError(
                    BackendErrorKind.SCHEMA_VIOLATION,
                    "Missing agy terminal result event",
                    spec.backend,
                    spec.model,
                )
            cli_utils._validate_event(spec, result_envelope, json.dumps(result_envelope))
            extracted = _extract_payload(result_envelope, req.output_schema is not None)
            return parse_result(spec, req, extracted, elapsed, events)

        try:
            envelope = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BackendError(
                BackendErrorKind.SCHEMA_VIOLATION,
                "Invalid agy JSON envelope",
                spec.backend,
                spec.model,
            ) from exc
        if isinstance(envelope, dict):
            cli_utils._validate_event(spec, envelope, raw)
            raw = _extract_payload(envelope, req.output_schema is not None)
        return parse_result(spec, req, raw, elapsed, events)
