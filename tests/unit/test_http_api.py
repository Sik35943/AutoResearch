"""Offline wire-contract tests. All requests terminate in a MockTransport."""

import base64
import json

import httpx
import pytest

from autoresearch.backends.base import AgentInvocation, BackendError, BackendErrorKind
from autoresearch.backends.http_api import HTTPBackend
from autoresearch.models.manifest import ModelPinSpec

ENV = "AUTORESEARCH_MOCK_HTTP_API_KEY"
SECRET = "dummy-http-credential"
PIN = ModelPinSpec(backend="http_api", model="exact-model-3", reasoning_effort="high")
ANSWER = {"title": "测试"}
SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
    "additionalProperties": False,
}


@pytest.fixture
def invocation(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, SECRET)
    return AgentInvocation(
        role="critic",
        system_prompt="Check the evidence.",
        prompt="Verify this claim.",
        workdir=tmp_path,
        output_schema=SCHEMA,
    )


def client(protocol, handler):
    return HTTPBackend(
        base_url="https://sample.test",
        api_key_env=ENV,
        protocol=protocol,
        transport=httpx.MockTransport(handler),
    )


def reply(protocol, model=PIN.model, truncated=False):
    answer = json.dumps(ANSWER, ensure_ascii=False)
    if protocol == "gemini":
        candidate = {
            "finishReason": "MAX_TOKENS" if truncated else "STOP",
            "content": {"parts": [{"text": answer}]},
        }
        return httpx.Response(200, json={"modelVersion": model, "candidates": [candidate]})
    choice = {
        "finish_reason": "length" if truncated else "stop",
        "message": {"role": "assistant", "content": answer},
    }
    return httpx.Response(200, json={"model": model, "choices": [choice]})


@pytest.mark.parametrize("protocol", ["openai", "gemini"])
async def test_structured_multimodal_request(invocation, protocol):
    image = invocation.workdir / "plot.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    invocation.attached_images = [image]
    encoded = base64.b64encode(image.read_bytes()).decode()
    sent = []

    def record(request):
        sent.append(request)
        return reply(protocol)

    backend = client(protocol, record)
    health = await backend.check_health()
    assert SECRET not in str(health) and not sent
    result = await backend.invoke(PIN, invocation)
    assert (result.backend, result.model) == (PIN.backend, PIN.model)
    assert result.structured_json == ANSWER
    (request,) = sent
    assert request.method == "POST" and request.url.host == "sample.test"
    assert SECRET not in str(request.url) and SECRET.encode() not in request.content
    body = json.loads(request.content)
    if protocol == "openai":
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert body["model"] == PIN.model and body["reasoning_effort"] == PIN.reasoning_effort
        assert body["response_format"]["json_schema"]["schema"] == SCHEMA
        system, user = body["messages"]
        assert system == {"role": "system", "content": invocation.system_prompt}
        assert user["role"] == "user" and user["content"][0]["text"] == invocation.prompt
        assert user["content"][1]["image_url"]["url"] == f"data:image/png;base64,{encoded}"
    else:
        assert request.url.path == f"/v1beta/models/{PIN.model}:generateContent"
        assert request.headers["x-goog-api-key"] == SECRET
        config = body["generationConfig"]
        assert config["thinkingConfig"]["thinkingLevel"] == PIN.reasoning_effort.upper()
        assert config["responseMimeType"] == "application/json"
        assert config.get("responseJsonSchema", config.get("responseSchema")) == SCHEMA
        assert body["systemInstruction"]["parts"][0]["text"] == invocation.system_prompt
        text, plot = body["contents"][0]["parts"]
        assert text["text"] == invocation.prompt
        assert plot["inlineData"] == {"mimeType": "image/png", "data": encoded}


@pytest.mark.parametrize("protocol", ["openai", "gemini"])
@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, BackendErrorKind.AUTH_FAILED),
        (403, BackendErrorKind.AUTH_FAILED),
        (429, BackendErrorKind.RATE_LIMITED),
        (503, None),
    ],
)
async def test_provider_failure_is_immediate_and_redacted(invocation, protocol, status, kind):
    sent = []

    def reject(request):
        sent.append(request)
        return httpx.Response(status, json={"error": {"message": f"Rejected {SECRET}"}})

    with pytest.raises(BackendError) as caught:
        await client(protocol, reject).invoke(PIN, invocation)
    assert len(sent) == 1
    error = caught.value
    assert (error.backend, error.model) == (PIN.backend, PIN.model)
    if kind is not None:
        assert error.kind == kind
    assert SECRET not in str(error) and SECRET not in error.stderr


@pytest.mark.parametrize("protocol", ["openai", "gemini"])
@pytest.mark.parametrize("invalid", [{"model": "other-model"}, {"truncated": True}])
async def test_reject_mismatched_or_incomplete_generation(invocation, protocol, invalid):
    sent = []

    def respond(request):
        sent.append(request)
        return reply(protocol, **invalid)

    with pytest.raises(BackendError):
        await client(protocol, respond).invoke(PIN, invocation)
    assert len(sent) == 1


async def test_network_retry_limit_preserves_pin(invocation):
    sent = []

    def offline(request):
        sent.append(request)
        raise httpx.ConnectError("Connection reset", request=request)

    with pytest.raises(BackendError):
        await client("openai", offline).invoke(PIN, invocation)
    assert 1 <= len(sent) <= 3
    for request in sent:
        assert request.url == sent[0].url and request.content == sent[0].content
        assert json.loads(request.content)["model"] == PIN.model
        assert json.loads(request.content)["reasoning_effort"] == PIN.reasoning_effort


async def test_wrong_backend_pin_never_leaves_process(invocation):
    backend = client("openai", lambda request: pytest.fail("unexpected request"))
    other = PIN.model_copy(update={"backend": "codex_cli"})
    with pytest.raises(BackendError):
        await backend.invoke(other, invocation)


async def test_local_endpoint_without_key(invocation, monkeypatch):
    monkeypatch.delenv(ENV)

    def handle(request):
        assert "authorization" not in request.headers
        assert request.url.path == "/v1/chat/completions"
        return reply("openai")

    backend = HTTPBackend("http://127.0.0.1:11434/v1/", ENV, transport=httpx.MockTransport(handle))
    assert (await backend.check_health())["available"]
    assert (await backend.invoke(PIN, invocation)).structured_json == ANSWER


@pytest.mark.parametrize(
    "url", ["https://sample.test", "http://sample.test", "https://sample.test?key=private"]
)
async def test_bad_credentials_are_rejected_before_transport(invocation, monkeypatch, url):
    if url == "https://sample.test":
        monkeypatch.delenv(ENV)
    transport = httpx.MockTransport(lambda _: pytest.fail("unexpected request"))
    backend = HTTPBackend(url, ENV, transport=transport)
    assert not (await backend.check_health())["available"]
    with pytest.raises(BackendError) as caught:
        await backend.invoke(PIN, invocation)
    assert SECRET not in str(caught.value)


async def test_echoed_secret_cannot_enter_successful_result(invocation):
    payload = reply("openai").json()
    payload["choices"][0]["message"]["content"] = json.dumps({"title": SECRET})
    backend = client("openai", lambda request: httpx.Response(200, json=payload))
    with pytest.raises(BackendError) as caught:
        await backend.invoke(PIN, invocation)
    assert SECRET not in str(caught.value) and SECRET not in caught.value.stderr


async def test_quota_error_and_effort_mismatch(invocation):
    payload = reply("openai").json()
    payload["reasoning_effort"] = "low"
    for response, kind in (
        (
            httpx.Response(429, json={"error": {"code": "insufficient_quota"}}),
            BackendErrorKind.QUOTA_EXHAUSTED,
        ),
        (httpx.Response(200, json=payload), BackendErrorKind.MODEL_UNAVAILABLE),
    ):
        backend = client("openai", lambda request, response=response: response)
        with pytest.raises(BackendError) as caught:
            await backend.invoke(PIN, invocation)
        assert caught.value.kind == kind
