"""Common backend boundary. All failures are terminal for the current invocation."""

import json
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

from jsonschema import Draft202012Validator, ValidationError
from pydantic import BaseModel, Field, model_validator

from ..models.manifest import CliTimeoutMode, ModelPinSpec


class BackendErrorKind(StrEnum):
    RATE_LIMITED = "rate_limited"
    QUOTA_EXHAUSTED = "quota_exhausted"
    AUTH_FAILED = "auth_failed"
    MODEL_UNAVAILABLE = "model_unavailable"
    TIMEOUT = "timeout"
    SUBPROCESS_FAILED = "subprocess_failed"
    SCHEMA_VIOLATION = "schema_violation"


class BackendError(Exception):
    def __init__(
        self,
        kind: BackendErrorKind,
        message: str,
        backend: str,
        model: str,
        stderr: str = "",
        exit_code: int | None = None,
    ):
        super().__init__(message)
        self.kind = BackendErrorKind(kind)
        self.message = message
        self.backend = backend
        self.model = model
        self.stderr = stderr
        self.exit_code = exit_code


class AgentInvocation(BaseModel):
    role: str
    branch_id: str | None = None
    prompt: str
    system_prompt: str
    workdir: Path
    sandbox_mode: Literal["read-only", "workspace-write"] = "read-only"
    output_schema: dict | None = None
    attached_images: list[Path] = Field(default_factory=list)
    timeout_seconds: int = Field(default=900, gt=0)
    cli_timeout_mode: CliTimeoutMode = "total"
    native: bool = False
    session_id: UUID | None = None
    organize_for: Literal["explorer", "synthesizer", "director", "harvester"] | None = None

    @property
    def persistent_branch(self) -> bool:
        return self.native and self.role in {"explorer", "synthesizer"}

    @model_validator(mode="after")
    def isolation(self):
        if self.session_id and not self.persistent_branch:
            raise ValueError("Only branch researchers can resume a CLI session")
        if self.native and (
            self.output_schema
            or self.role not in {"director", "explorer", "synthesizer", "harvester", "manuscript"}
        ):
            raise ValueError("Native execution requires an unstructured research role")
        if (self.role == "organizer") != (self.organize_for is not None):
            raise ValueError("The organizer must inherit its author's pin")
        return self


class AgentResult(BaseModel):
    raw_text: str
    structured_json: dict | None = None
    backend: str
    model: str
    duration_seconds: float
    events_log: list[dict] = Field(default_factory=list)
    session_id: UUID | None = None


def session_from(event: dict, backend: str) -> UUID | None:
    if backend == "codex_cli" and event.get("type") == "thread.started":
        value = event.get("thread_id")
    elif backend == "agy_cli" and event.get("event") in {"init", "result"}:
        payload = event.get(event["event"])
        value = event.get("conversation_id") or (
            payload.get("conversation_id") if isinstance(payload, dict) else None
        )
    else:
        return None
    return UUID(str(value)) if value else None


Stream = Callable[[dict], Awaitable[None]]


class AgentBackend(Protocol):
    async def check_health(self) -> dict: ...
    async def invoke(
        self, spec: ModelPinSpec, req: AgentInvocation, on_stream: Stream | None = None
    ) -> AgentResult: ...


def classify_error(text: str) -> BackendErrorKind | None:
    normalized = text.lower().replace("_", " ").replace("-", " ")
    for pattern, kind in (
        (r"quota|usage limit|credit balance|billing limit", BackendErrorKind.QUOTA_EXHAUSTED),
        (r"\b429\b|rate limit|too many requests|resource exhausted", BackendErrorKind.RATE_LIMITED),
        (
            r"\b(401|403)\b|unauthori[sz]ed|authentication|forbidden|invalid api key|not logged in|login required",
            BackendErrorKind.AUTH_FAILED,
        ),
        (
            r"model (?:not found|unavailable|unsupported)|unsupported model|model .*does not exist|invalid model selection|conflicts with --effort|--effort is not supported",
            BackendErrorKind.MODEL_UNAVAILABLE,
        ),
        (r"timed out|timeout exceeded|deadline exceeded", BackendErrorKind.TIMEOUT),
    ):
        if re.search(pattern, normalized):
            return kind
    return None


def check_pin(spec: ModelPinSpec, backend: str, model: str | None = None) -> None:
    if spec.backend != backend or (model is not None and spec.model != model):
        raise BackendError(
            BackendErrorKind.MODEL_UNAVAILABLE,
            f"Strict pin mismatch: expected {spec.backend}/{spec.model}, received {backend}/{model}",
            spec.backend,
            spec.model,
        )


def parse_result(
    spec: ModelPinSpec, req: AgentInvocation, raw: str, duration: float, events: list | None = None
) -> AgentResult:
    data = None
    if req.output_schema is not None:
        try:
            if not raw.strip():
                raise ValueError("empty response")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise TypeError("expected an object")
            Draft202012Validator(req.output_schema).validate(data)
        except (ValueError, TypeError, ValidationError) as exc:
            if isinstance(exc, ValidationError):
                detail = f"field {exc.json_path} failed {exc.validator} validation"
            elif isinstance(exc, json.JSONDecodeError):
                detail = f"expected one JSON object (line {exc.lineno}, column {exc.colno}, {len(raw)} characters)"
            else:
                detail = str(exc)
            raise BackendError(
                BackendErrorKind.SCHEMA_VIOLATION,
                f"Invalid {req.role} response: {detail[:500]}",
                spec.backend,
                spec.model,
            ) from exc
    return AgentResult(
        raw_text=raw,
        structured_json=data,
        backend=spec.backend,
        model=spec.model,
        duration_seconds=duration,
        events_log=events or [],
    )
