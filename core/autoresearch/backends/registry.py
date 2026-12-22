import asyncio

from ..config import MachineConfig
from ..models.manifest import ModelPolicy
from .agy_cli import AgyCLI
from .base import AgentBackend, AgentInvocation, BackendError, BackendErrorKind, check_pin
from .codex_cli import CodexCLI
from .http_api import HTTPBackend


def create_backend(name: str, config: MachineConfig) -> AgentBackend:
    factories = {"codex_cli": CodexCLI, "agy_cli": AgyCLI, "http_api": HTTPBackend}
    return factories[name](**getattr(config.backends, name).model_dump())


async def probe_backends(config: MachineConfig) -> dict:
    async def probe(name):
        try:
            return await create_backend(name, config).check_health()
        except (ValueError, OSError, BackendError, TimeoutError) as error:
            return {"available": False, "detail": str(error)}

    names = ("codex_cli", "agy_cli", "http_api")
    return dict(zip(names, await asyncio.gather(*(probe(name) for name in names)), strict=True))


async def invoke_pinned(
    policy: ModelPolicy,
    req: AgentInvocation,
    config: MachineConfig,
    backend: AgentBackend | None = None,
    on_stream=None,
):
    """A single dispatch. The injection seam is available only to Python callers."""
    spec = policy.for_role(req.organize_for or req.role, req.branch_id)
    if policy.strict_pin is not True or policy.halt_on_error is not True:
        raise BackendError(
            BackendErrorKind.MODEL_UNAVAILABLE,
            "Strict model policy required",
            spec.backend,
            spec.model,
        )
    adapter = create_backend(spec.backend, config) if backend is None else backend
    result = await adapter.invoke(spec, req, on_stream=on_stream)
    check_pin(spec, result.backend, result.model)
    return result
