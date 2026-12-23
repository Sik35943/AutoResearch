"""AutoResearch V2 architecture models and typed handoff/decision contracts."""

from typing import Literal, Self

from pydantic import ConfigDict, Field, NonNegativeFloat, PositiveInt, StrictBool, model_validator

from .common import Identifier, Record, Text
from .verdicts import BranchProposal, CandidateCard, WantProposal

OrchestrationMode = Literal["v1_legacy", "v2_planner", "v2_hierarchical"]
TaskOutcome = Literal[
    "supported", "refuted", "inconclusive", "blocked", "engineering_failed", "partial"
]
SubmissionStage = Literal["early", "final", "correction"]
FailureCategory = Literal[
    "counterexample",
    "inconclusive",
    "engineering_failed",
    "format_error",
    "control_error",
    "uncertain",
]
InboxPriority = Literal["CRITICAL", "HIGH", "NORMAL", "LOW"]
InboxStatus = Literal["PENDING", "READ", "HANDLED"]
DependencyMode = Literal["ALL", "ANY", "OPTIONAL"]
ClaimType = Literal[
    "numerical_phenomenon",
    "algorithm_comparison",
    "analytic_formal",
    "counterexample_negative",
    "literature_fact",
]
ValidityStatus = Literal["UNVERIFIED", "VALID", "CONTESTED", "NARROWED", "RETRACTED"]
ChallengeSeverity = Literal["CRITICAL", "ADVISORY"]
ChallengeStatus = Literal[
    "OPEN", "RESOLVED_DISMISSED", "RESOLVED_NARROWED", "RESOLVED_RETRACTED"
]
ContextUseKind = Literal["PROVIDED", "USED_AS_BASIS", "HISTORICAL_CHALLENGE"]
SearchJobStatus = Literal["PENDING", "RUNNING", "COMPLETED", "FAILED", "CANCELLED", "UNAVAILABLE"]
ScopeActionType = Literal[
    "dispatch_task",
    "request_search",
    "request_verification",
    "request_harvest",
    "challenge_claim",
    "narrow_claim",
    "suspend_scope",
    "close_scope",
    "escalate_to_parent",
    "handoff_scope",
    "reopen_task",
    "recommend_complete",
    "no_action",
]


class PoolConfig(Record):
    """Per-pool concurrency quotas following §16.4."""

    research: PositiveInt = 5
    planning: PositiveInt = 1
    verification: PositiveInt = 1
    search: PositiveInt = 1

    def scale_for(self, max_parallel_workers: int) -> dict[str, int | bool]:
        """Return effective pool limits for a host's max_parallel_workers setting."""
        n = max(1, int(max_parallel_workers))
        if n == 1:
            return {
                "research": 1,
                "planning": 1,
                "verification": 1,
                "search": 1,
                "shared_single_slot": True,
                "can_preempt_for_planning": False,
            }
        if n == 2:
            return {
                "research": 1,
                "planning": 1,
                "verification": 1,
                "search": 1,
                "shared_single_slot": False,
                "reserved_non_research": 1,
                "can_preempt_for_planning": True,
            }
        if n <= 4:
            return {
                "research": max(1, n - 2),
                "planning": min(self.planning, 1),
                "verification": min(self.verification, 1),
                "search": 1,
                "shared_single_slot": False,
                "can_preempt_for_planning": True,
            }
        # n >= 5
        planning = min(self.planning, max(1, n - 3))
        verification = min(self.verification, max(1, n - planning - 2))
        search = min(self.search, max(1, n - planning - verification - 1))
        research = max(1, n - planning - verification - search)
        return {
            "research": research,
            "planning": planning,
            "verification": verification,
            "search": search,
            "shared_single_slot": False,
            "can_preempt_for_planning": True,
        }


class ArchitectureConfig(Record):
    """Independent capability switches per V2 §20 and §21.1."""

    mode: OrchestrationMode = "v2_hierarchical"
    direct_handoff: StrictBool = True
    async_literature: StrictBool = True
    async_harvest: StrictBool = True
    strict_guards: StrictBool = True
    directed_context: StrictBool = True
    cross_direction_matching: StrictBool = False
    max_scope_depth: int = Field(default=1, ge=0, le=4)
    machine_hard_cap: StrictBool = False
    independent_eval_tracking: StrictBool = True
    structured_acceptance: StrictBool = True
    pools: PoolConfig = Field(default_factory=PoolConfig)


class SearchJobSpec(Record):
    """Explicit background literature/source search request (§15.1)."""

    query: Text
    question: str = ""
    already_checked: list[str] = Field(default_factory=list)
    excluded_paths: list[str] = Field(default_factory=list)
    stance: Literal["support", "counterevidence", "neutral"] = "neutral"
    allowed_sources: list[Literal["local", "exa"]] = Field(
        default_factory=lambda: ["local", "exa"]
    )
    freshness: Literal["any", "latest"] = "any"
    stop_condition: str = ""
    budget_limit: dict = Field(default_factory=dict)


class ClaimSupportSpec(Record):
    """A single conjunctive support path (AND over premise_refs); multiple rows form OR."""

    premise_refs: list[str] = Field(default_factory=list)
    source_group_id: str = "default"
    shared_calibration_refs: list[str] = Field(default_factory=list)


class ClaimChallengeSpec(Record):
    """An explicit challenge/counterexample targeting a claim revision (§14.3)."""

    claim_id: Identifier
    claim_revision: PositiveInt = 1
    quantifier_target: str = ""
    witness: dict = Field(default_factory=dict)
    severity: ChallengeSeverity = "CRITICAL"
    challenger_ref: str = ""


class ResultIdentity(Record):
    """Host-assigned identity attached to a direct handoff envelope (§12.2)."""

    scope_id: str
    task_id: str
    attempt_id: str
    experiment_id: str
    replicate_id: str = "rep-1"
    purpose: str = "explore"
    submission_id: str
    input_snapshot: str = ""
    lease_epoch: int = Field(ge=0)
    run_epoch: int = Field(ge=0)
    policy_version: int = Field(default=1, ge=1)
    author_call_id: int | None = None


class ResearchResultBody(Record):
    """Content authored by a research node (§12.2)."""

    task_outcome: TaskOutcome
    question: str = ""
    observed: list[str] = Field(default_factory=list)
    interpretation: str = ""
    scope: list[str] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    finding_refs: list[str] = Field(default_factory=list)
    candidate_claims: list[str] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)
    reopen_when: list[str] = Field(default_factory=list)
    suggested_action: str = ""
    candidate_cards: list[CandidateCard] = Field(default_factory=list)
    child_branches: list[BranchProposal] = Field(default_factory=list)
    want_items: list[WantProposal] = Field(default_factory=list)
    search_requests: list[SearchJobSpec] = Field(default_factory=list)
    challenges: list[ClaimChallengeSpec] = Field(default_factory=list)
    summary_markdown: str = ""


class ResearchResultV2(Record):
    """Author-facing direct handoff contract (research-result/v2)."""

    schema_name: Literal["research-result/v2"] = Field(default="research-result/v2", alias="schema")
    identity: ResultIdentity | None = None
    result: ResearchResultBody

    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class SubmissionEnvelope(Record):
    """Envelope accepted by delivery.accept_report (§13.4)."""

    attempt_id: str
    submission_id: str
    stage: SubmissionStage = "final"
    finding_id: str
    revision: PositiveInt = 1
    body: ResearchResultBody
    t0_ready_at: str | None = None
    lease_epoch: int = Field(ge=0)
    run_epoch: int = Field(default=0, ge=0)
    policy_version: int = Field(default=1, ge=1)
    author_call_id: int | None = None
    author_pin: dict | None = None
    extractor_pin: dict | None = None
    purpose: str = "verify_finding"
    rule_version: str = "v2"
    evidence_bundle_hash: str = ""
    replicate_id: str = "rep-1"
    scope_id: str | None = None
    task_id: str | None = None
    branch_id: str | None = None


class CompetingHypothesis(Record):
    id: str
    description: str
    scope_conditions: list[str] = Field(default_factory=list)


class CandidateActionSpec(Record):
    action_id: str
    kind: str
    description: str
    predictions: dict[str, str] = Field(default_factory=dict)
    predicted_intervals: dict[str, tuple[str, str]] = Field(default_factory=dict)
    unit: str = ""
    error_bound: str | None = None
    estimated_cost: dict = Field(default_factory=dict)
    irreversible: StrictBool = False


class DecisionRecord(Record):
    """Structured research decision record (§16.1)."""

    question: str
    current_decision: str
    acceptance_item_ids: list[str] = Field(default_factory=list)
    competing_hypotheses: list[CompetingHypothesis] = Field(default_factory=list)
    candidate_actions: list[CandidateActionSpec] = Field(default_factory=list)
    distinguishing_basis: str = ""
    falsification_rules: dict[str, str] = Field(default_factory=dict)
    cost_estimate: dict = Field(default_factory=dict)
    basis_versions: dict[str, int] = Field(default_factory=dict)
    rationale: str = ""
    reopen_when: list[str] = Field(default_factory=list)
    post_hoc_outcome: str | None = None


class ScopeAction(Record):
    action_type: ScopeActionType
    action_key: str | None = None
    payload: dict = Field(default_factory=dict)


class ScopeDecisionOutput(Record):
    """Output contract for Direction Lead (scope_lead) and V2 Global Planner decisions."""

    decision_record: DecisionRecord | None = None
    actions: list[ScopeAction] = Field(default_factory=list)
    handled_event_ids: list[int] = Field(default_factory=list)
    memory_update: str | None = None
    memory_omissions: list[str] = Field(default_factory=list)
    summary_markdown: Text


class EvidenceBundle(Record):
    """Frozen provenance bundle captured at candidate evaluation (§17)."""

    input_hashes: dict[str, str] = Field(default_factory=dict)
    script_uri: str | None = None
    script_sha256: str | None = None
    env_fingerprint: str | None = None
    sandbox_mode: str | None = None
    docker_image: str | None = None
    dependency_versions: dict[str, str] = Field(default_factory=dict)
    hardware_summary: str | None = None
    command_spec: str | None = None
    seed: int | str | None = None
    stop_condition: str | None = None
    artifact_uris: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)


class EvalDatasetSpec(Record):
    dataset_id: str
    source_fingerprint: str
    role: Literal["EXPLORATION", "VALIDATION", "BLIND_FINAL"]
    sampling_unit: str = "sample"
    calibration_ref: str = ""
    split_version: str = "v1"
    isolation_verified: StrictBool = True
    aliases: list[str] = Field(default_factory=list)


class AcceptanceItemSpec(Record):
    item_id: str
    version: PositiveInt = 1
    original_text: Text
    required_evidence_types: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    rule: str = "requires_valid_bound_claim"
    scope_conditions: list[str] = Field(default_factory=list)
    accepts_refutation: StrictBool = False
    requires_human_confirm: StrictBool = False
    task_namespace: str = "main"


class FourAxisStatus(Record):
    """Independent 4-axis completion report (§17.2)."""

    scientific_status: Literal[
        "SATISFIED", "CONDITIONAL", "REFUTED", "INSUFFICIENT_EVIDENCE", "UNEVALUATED"
    ]
    execution_status: Literal[
        "IDLE", "RUNNING", "WAITING_EXTERNAL", "PAUSED", "STOPPED_DISPATCH", "FINISHED"
    ]
    accounting_status: Literal["SETTLED", "PENDING_RECONCILE", "UNCERTAIN_HOLD", "EXHAUSTED"]
    deliverable_status: Literal["DRAFT", "INTERNAL_REVIEWABLE", "NEEDS_REVISION", "APPROVED"]
    accounting_boundary: Literal["project_only", "machine_hard_cap"] = "project_only"
    items: list[dict] = Field(default_factory=list)
    open_challenges: int = 0
    uncertain_tickets: int = 0
    blockers: list[str] = Field(default_factory=list)


class CrossDirectionHint(Record):
    match_id: str
    source_event_id: int
    source_scope_id: str
    target_scope_id: str
    target_problem_version: int = 1
    source_evidence_ref: str
    trigger_kind: Literal[
        "indistinguishable_explanations",
        "critical_challenge",
        "reusable_method",
        "repeated_stall",
    ]
    why_relevant: str
    mismatched_conditions: list[str] = Field(default_factory=list)
    status: Literal["SUGGESTED", "IGNORED", "FOLLOWED_UP", "BOUND_DEP", "REJECTED"] = "SUGGESTED"
    disposition_reason: str | None = None


class HintDisposition(Record):
    status: Literal["IGNORED", "FOLLOWED_UP", "BOUND_DEP", "REJECTED"]
    reason: Text


class ScopeHandoffRequest(Record):
    new_owner: Text
    reason: str = ""


class ClaimChallengeRequest(Record):
    claim_revision: PositiveInt = 1
    quantifier_target: str = ""
    witness: dict = Field(default_factory=dict)
    severity: ChallengeSeverity = "CRITICAL"
    challenger_ref: str = "operator"


class MachineBudgetCaps(Record):
    """Optional machine-wide reservation caps (only enforced when machine_hard_cap=True)."""

    call_slot: NonNegativeFloat | None = None

    @model_validator(mode="after")
    def validate_positive_if_set(self) -> Self:
        if self.call_slot is not None and self.call_slot < 1:
            raise ValueError("call_slot cap must be >= 1 when set")
        return self
