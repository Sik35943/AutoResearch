from enum import StrEnum
from typing import Self

from pydantic import Field, NonNegativeInt, model_validator

from .common import CapsuleURI, Identifier, Record, Text, Timestamped


class NodeStatus(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    BLOCKED = "BLOCKED"
    HIBERNATED = "HIBERNATED"
    INTERRUPTED = "INTERRUPTED"
    PRUNED = "PRUNED"
    VERIFIED = "VERIFIED"
    SOLVED = "SOLVED"


class EpistemicMove(StrEnum):
    AXIOM_INIT = "AXIOM_INIT"
    REFORMULATION = "REFORMULATION"
    TOY_PROBE = "TOY_PROBE"
    OBSTRUCTION_BREAK = "OBSTRUCTION_BREAK"
    DEEP_DERIVATION = "DEEP_DERIVATION"
    SYNTHESIS = "SYNTHESIS"


def research_role(epistemic_move: str) -> str:
    return "synthesizer" if epistemic_move == EpistemicMove.SYNTHESIS else "explorer"


class BranchNode(Timestamped):
    id: Identifier
    parent_id: Identifier | None = None
    merged_from: list[Identifier] = Field(default_factory=list)
    title: Text
    epistemic_move: EpistemicMove
    niche_tag: Text
    hypothesis: Text
    status: NodeStatus = NodeStatus.PENDING
    priority_score: float = 0.5
    ucb_visits: NonNegativeInt = 0
    ucb_value: float = 0.0
    blocked_by_want_id: Identifier | None = None
    workspace_uri: CapsuleURI = Field(
        default_factory=lambda data: f"capsule://branches/{data['id']}", validate_default=True
    )
    provenance_backend: str | None = None
    provenance_model: str | None = None
    summary: str | None = None

    @model_validator(mode="after")
    def check_workspace(self) -> Self:
        if self.workspace_uri != f"capsule://branches/{self.id}":
            raise ValueError("workspace URI must identify this branch")
        return self


class Edge(Record):
    source: Identifier
    target: Identifier
