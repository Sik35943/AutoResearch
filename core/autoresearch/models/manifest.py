from typing import Annotated, Literal, Self, get_args
from uuid import uuid4

from pydantic import Field, PositiveFloat, PositiveInt, StrictBool, field_validator, model_validator

from .common import Identifier, Record, Text, utc_now
from .v2 import ArchitectureConfig

StandardEffort = Literal["low", "medium", "high", "xhigh"]
CodexEffort = Literal[StandardEffort, "max", "ultra", "persistent"]
CODEX_EFFORTS = get_args(CodexEffort)


class ModelPinSpec(Record, frozen=True):
    backend: Literal["codex_cli", "agy_cli", "http_api"]
    model: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:/@+-]*$")
    reasoning_effort: CodexEffort | None = None

    @model_validator(mode="after")
    def check_backend_effort(self) -> Self:
        if (
            self.backend != "codex_cli"
            and self.reasoning_effort is not None
            and (self.reasoning_effort not in get_args(StandardEffort))
        ):
            raise ValueError("当前后端不能使用 Codex 专属推理强度")
        return self


class RoleOverrides(Record, frozen=True):
    director: ModelPinSpec | None = None
    scope_lead: ModelPinSpec | None = None
    explorer: ModelPinSpec | None = None
    critic: ModelPinSpec | None = None
    harvester: ModelPinSpec | None = None
    synthesizer: ModelPinSpec | None = None
    manuscript: ModelPinSpec | None = None
    literature: ModelPinSpec | None = None


BranchRole = Literal["explorer", "synthesizer", "critic", "harvester"]
BranchPins = Annotated[dict[BranchRole, ModelPinSpec], Field(min_length=1)]


class ModelPolicy(Record, frozen=True):
    strict_pin: Literal[True] = True
    halt_on_error: Literal[True] = True
    default: ModelPinSpec
    role_overrides: RoleOverrides = Field(default_factory=RoleOverrides)
    branch_overrides: dict[Identifier, BranchPins] = Field(default_factory=dict)

    @field_validator("strict_pin", "halt_on_error", mode="before")
    @classmethod
    def must_be_enabled(cls, value: object) -> bool:
        if value is not True:
            raise ValueError("model pinning and fail-fast halt must be true")
        return True

    def for_role(self, role: str, branch_id: str | None = None) -> ModelPinSpec:
        if role not in RoleOverrides.model_fields:
            raise ValueError(f"unknown role: {role}")
        if branch_id and (pin := self.branch_overrides.get(branch_id, {}).get(role)):
            return pin
        if (override := getattr(self.role_overrides, role)) is not None:
            return override
        if role == "scope_lead" and self.role_overrides.director is not None:
            return self.role_overrides.director
        return self.default


class Problem(Record):
    title: Text
    statement: Text
    success_criteria: list[str] = Field(default_factory=list)
    initial_axioms: list[str] = Field(default_factory=list)
    known_barriers: list[str] = Field(default_factory=list)
    hidden_assumptions: list[str] = Field(default_factory=list)


class EnabledTools(Record):
    python_sandbox: StrictBool = True
    exa_search: StrictBool = True
    local_references: StrictBool = True
    lean4: StrictBool | Literal["auto"] = "auto"
    z3: StrictBool | Literal["auto"] = "auto"
    latex_compile: StrictBool | Literal["auto"] = "auto"


CliTimeoutMode = Literal["unlimited", "total", "idle"]


def default_cli_timeout(seconds: int) -> CliTimeoutMode:
    # Legacy projects always wrote 900, even when no limit was chosen in the UI.
    return "unlimited" if seconds == 900 else "total"


class Execution(Record):
    max_iterations: PositiveInt | None = None
    max_wall_hours: PositiveFloat | None = None
    agy_reserve_percent: int = Field(default=0, ge=0, le=99)
    codex_reserve_percent: int = Field(default=0, ge=0, le=99)
    branch_timeout_seconds: PositiveInt = 900
    cli_timeout_mode: CliTimeoutMode = Field(
        default_factory=lambda data: default_cli_timeout(data["branch_timeout_seconds"])
    )
    sandbox_timeout_seconds: PositiveInt = 120
    sandbox_memory_mb: PositiveInt = 4096
    enabled_tools: EnabledTools = Field(default_factory=EnabledTools)
    architecture: ArchitectureConfig = Field(default_factory=ArchitectureConfig)


class Manifest(Record):
    schema_version: Literal[1, 2] = 2
    project_id: Identifier = Field(default_factory=lambda: "proj_" + uuid4().hex)
    name: Text
    created_at: str = Field(default_factory=utc_now)
    problem: Problem
    model_policy: ModelPolicy
    execution: Execution = Field(default_factory=Execution)

    @model_validator(mode="before")
    @classmethod
    def legacy_manifest_defaults(cls, data: object) -> object:
        # Preserve V1 execution semantics when loading legacy schema_version=1 manifests
        # that predate execution.architecture (§21.2).
        if isinstance(data, dict) and data.get("schema_version") == 1:
            execution = data.get("execution")
            if execution is None:
                data = {**data, "execution": {"architecture": {"mode": "v1_legacy"}}}
            elif isinstance(execution, dict) and "architecture" not in execution:
                data = {
                    **data,
                    "execution": {**execution, "architecture": {"mode": "v1_legacy"}},
                }
        return data

    @model_validator(mode="after")
    def check_stop_condition(self) -> Self:
        pins = self.model_policy
        persistent = (
            pins.default.reasoning_effort == "persistent"
            or any(
                pins.for_role(role).reasoning_effort == "persistent"
                for role in RoleOverrides.model_fields
            )
            or any(
                pin.reasoning_effort == "persistent"
                for overrides in pins.branch_overrides.values()
                for pin in overrides.values()
            )
        )
        if persistent and not any(item.strip() for item in self.problem.success_criteria):
            raise ValueError("选择 persistent 时，请填写至少一条可验证的验收标准。")
        return self
