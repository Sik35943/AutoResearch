"""One request context per invocation. A provider response never selects a new pin."""

import asyncio
import base64
import mimetypes
import os
import re
from time import monotonic
from urllib.parse import quote

import httpx

from .base import (
    AgentInvocation,
    AgentResult,
    BackendError,
    ModelPinSpec,
    Stream,
    check_pin,
    classify_error,
    parse_result,
)
from .base import BackendErrorKind as Kind


def _images(req: AgentInvocation):
    for path in req.attached_images:
        mime = mimetypes.guess_type(path.name)[0]
        if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
            raise ValueError("Unsupported image type")
        yield mime, base64.b64encode(path.read_bytes()).decode("ascii")


def _openai(spec: ModelPinSpec, req: AgentInvocation) -> dict:
    user = {"role": "user", "content": req.prompt}
    if req.attached_images:
        user["content"] = [{"type": "text", "text": req.prompt}] + [
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
            for mime, data in _images(req)
        ]
    payload = {
        "model": spec.model,
        "messages": [{"role": "system", "content": req.system_prompt}, user],
    }
    if spec.reasoning_effort:
        payload["reasoning_effort"] = spec.reasoning_effort
    if req.output_schema is not None:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "research_output", "schema": req.output_schema},
        }
    return payload


def _gemini(spec: ModelPinSpec, req: AgentInvocation) -> dict:
    options = {}
    if spec.reasoning_effort:
        options["thinkingConfig"] = {"thinkingLevel": spec.reasoning_effort.upper()}
    if req.output_schema is not None:
        options.update(responseMimeType="application/json", responseJsonSchema=req.output_schema)
    parts = [{"text": req.prompt}] + [
        {"inlineData": {"mimeType": mime, "data": data}} for mime, data in _images(req)
    ]
    return {
        "systemInstruction": {"parts": [{"text": req.system_prompt}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": options,
    }


class HTTPBackend:
    def __init__(
        self,
        base_url: str,
        api_key_env: str = "OPENAI_API_KEY",
        protocol: str = "openai",
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = base_url.strip().rstrip("/")
        self.api_key_env = api_key_env
        self.protocol = protocol
        self.transport = transport

    def _configuration(self) -> tuple[str, str]:
        url = httpx.URL(self.base_url)
        local = url.host in {"localhost", "127.0.0.1", "::1"}
        if (
            self.protocol not in {"openai", "gemini"}
            or not url.host
            or url.scheme not in {"http", "https"}
            or url.userinfo
            or url.query
            or url.fragment
        ):
            raise ValueError("Configure a provider URL without credentials, query or fragment")
        key = os.getenv(self.api_key_env, "").strip() if self.api_key_env else ""
        if key and url.scheme != "https" and not local:
            raise ValueError("Sending an API key requires HTTPS or a loopback address")
        if not key and self.api_key_env and not local:
            raise PermissionError("Configured API key environment variable is unset")
        prefix = self.base_url
        if url.path in ("", "/"):
            prefix += "/v1beta" if self.protocol == "gemini" else "/v1"
        return prefix, key

    async def check_health(self) -> dict:
        """Doctor checks local configuration without spending tokens or exposing secrets."""
        try:
            self._configuration()
        except (httpx.InvalidURL, ValueError, PermissionError) as exc:
            reason = "Invalid HTTP endpoint" if isinstance(exc, httpx.InvalidURL) else str(exc)
            return {"available": False, "reason": reason}
        return {"available": True, "protocol": self.protocol}

    async def _post(self, url, headers, payload, timeout) -> httpx.Response:
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(transport=self.transport, timeout=timeout, trust_env=False) as client,
        ):
            for attempt in range(3):
                try:
                    return await client.post(url, headers=headers, json=payload)
                except (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError):
                    if attempt == 2:
                        raise
                    await asyncio.sleep(0.1 * (attempt + 1))

    async def invoke(
        self, spec: ModelPinSpec, req: AgentInvocation, on_stream: Stream | None = None
    ) -> AgentResult:
        check_pin(spec, "http_api")
        start = monotonic()
        gemini = self.protocol == "gemini"
        try:
            prefix, key = self._configuration()
        except PermissionError as exc:
            raise BackendError(Kind.AUTH_FAILED, str(exc), spec.backend, spec.model) from None
        except (httpx.InvalidURL, ValueError):
            raise BackendError(
                Kind.MODEL_UNAVAILABLE, "Invalid HTTP endpoint", spec.backend, spec.model
            ) from None

        try:
            if gemini:
                model = spec.model.removeprefix("models/")
                if "/" in model or not model:
                    raise ValueError("Invalid Gemini model")
                url = f"{prefix}/models/{quote(model, safe='')}:generateContent"
                headers = {"x-goog-api-key": key} if key else {}
                payload = _gemini(spec, req)
            else:
                url = (
                    prefix if prefix.endswith("/chat/completions") else prefix + "/chat/completions"
                )
                headers = {"Authorization": "Bearer " + key} if key else {}
                payload = _openai(spec, req)
            response = await self._post(url, headers, payload, req.timeout_seconds)
        except (TimeoutError, httpx.TimeoutException):
            raise BackendError(
                Kind.TIMEOUT, "Provider request timed out", spec.backend, spec.model
            ) from None
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
            message = f"HTTP request failed ({type(exc).__name__})"
            raise BackendError(Kind.SUBPROCESS_FAILED, message, spec.backend, spec.model) from None

        try:
            body = response.json()
        except ValueError:
            body = None
        if not response.is_success or (isinstance(body, dict) and body.get("error")):
            detail = response.text.replace(key, "[redacted]") if key else response.text
            status = response.status_code
            kind = classify_error(detail)
            if status in (401, 403):
                kind = Kind.AUTH_FAILED
            elif status == 429 and kind != Kind.QUOTA_EXHAUSTED:
                kind = Kind.RATE_LIMITED
            elif status == 404:
                kind = Kind.MODEL_UNAVAILABLE
            elif status in (408, 504):
                kind = Kind.TIMEOUT
            raise BackendError(
                kind or Kind.SUBPROCESS_FAILED,
                f"HTTP {status}: {detail[:512]}",
                spec.backend,
                spec.model,
                stderr=detail[:2048],
                exit_code=status,
            )

        # A misconfigured gateway can echo request headers into a successful response.
        # Never commit these as research content or include them in validation errors.
        if key and re.search(rf"(?<!\w){re.escape(key)}(?!\w)", response.text):
            raise BackendError(
                Kind.SCHEMA_VIOLATION,
                "Provider response exposed a credential and was discarded",
                spec.backend,
                spec.model,
            )
        try:
            if gemini:
                actual = body.get("modelVersion")
                if actual and actual.removeprefix("models/") != spec.model.removeprefix("models/"):
                    check_pin(spec, "http_api", actual)
                item = body["candidates"][0]
                if item.get("finishReason", "STOP") != "STOP":
                    raise ValueError("Incomplete generation")
                raw = "".join(
                    part["text"] for part in item["content"]["parts"] if not part.get("thought")
                )
            else:
                check_pin(spec, "http_api", body.get("model"))
                if body.get("reasoning_effort", spec.reasoning_effort) != spec.reasoning_effort:
                    raise BackendError(
                        Kind.MODEL_UNAVAILABLE,
                        "Provider changed pinned reasoning effort",
                        spec.backend,
                        spec.model,
                    )
                item = body["choices"][0]
                if item.get("finish_reason", "stop") != "stop" or item["message"].get("refusal"):
                    raise ValueError("Incomplete generation")
                raw = item["message"]["content"]
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("Empty generation")
        except (ValueError, AttributeError, KeyError, IndexError, TypeError):
            raise BackendError(
                Kind.SCHEMA_VIOLATION,
                "Invalid or incomplete provider response",
                spec.backend,
                spec.model,
            ) from None
        event = {"type": "response.completed", "model": spec.model}
        key_name = "usageMetadata" if gemini else "usage"
        if isinstance(body.get(key_name), dict):
            event[key_name] = body[key_name]
        if on_stream:
            await on_stream(event)
        result = parse_result(spec, req, raw, monotonic() - start, [event])
        return result
