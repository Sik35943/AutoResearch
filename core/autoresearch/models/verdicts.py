"""Agents propose content. IDs, provenance, evidence and promotion belong to the engine."""

from typing import Literal, Self

from pydantic import Field, StrictBool, model_validator

from .blackboard import Tier
from .common import CapsuleURI, Identifier, Record, Text
from .tree import EpistemicMove


class BranchProposal(Record):
    title: Text
    epistemic_move: EpistemicMove
    niche_tag: Text
    hypothesis: Text
    merged_from: list[Identifier] = Field(default_factory=list)
    depends_on: list[Identifier] = Field(default_factory=list)
    priority_score: float = 0.5


class AxiomInitOutput(Record):
    initial_axioms: list[Text]
    known_barriers: list[Text]
    hidden_assumptions: list[Text]
    branches: list[BranchProposal] = Field(min_length=2, max_length=4)

    @model_validator(mode="after")
    def diverse_roots(self) -> Self:
        if len({b.niche_tag for b in self.branches}) < 2:
            raise ValueError("seed at least two distinct niches")
        return self


class CandidateCard(Record):
    tier: Tier
    card_type: Text
    title: Text
    statement: Text
    assumptions: list[str] = Field(default_factory=list)
    scope_boundary: str = ""
    repro_script_uri: CapsuleURI | None = None
    repro_script: Text | None = None
    depends_on: list[Identifier] = Field(default_factory=list)


class WantProposal(Record):
    title: Text
    formal_gap: Text
    known_context: str = ""
    keywords: list[Text] = Field(default_factory=list)


class ExplorerOutput(Record):
    outcome: Literal[
        "SPAWN_CHILDREN", "SUBMIT_CANDIDATE", "BLOCKED_NEEDS_WANT", "DEAD_END", "CONTINUE"
    ]
    candidate_cards: list[CandidateCard] = Field(default_factory=list)
    child_branches: list[BranchProposal] = Field(default_factory=list)
    want_items: list[WantProposal] = Field(default_factory=list)
    summary_markdown: Text

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        required = {
            "SPAWN_CHILDREN": "child_branches",
            "SUBMIT_CANDIDATE": "candidate_cards",
            "BLOCKED_NEEDS_WANT": "want_items",
        }
        if (field := required.get(self.outcome)) and not getattr(self, field):
            raise ValueError(f"{self.outcome} requires nonempty {field}")
        return self


class CriticVerdict(Record):
    verdict: Literal["PROMOTE_L2", "DOWNGRADE_L1", "REJECT_TO_L_NEG"]
    reason: Text
    counterexample_script: Text | None = None


class HarvesterOutput(Record):
    candidate_cards: list[CandidateCard]


class NichePriority(Record):
    niche_tag: Text
    priority_score: float


class DirectedBranch(BranchProposal):
    parent_id: Identifier | None = None


class DirectorOutput(Record):
    completed: StrictBool = False
    branches: list[DirectedBranch] = Field(default_factory=list)
    prune: list[Identifier] = Field(default_factory=list)
    priorities: list[NichePriority] = Field(default_factory=list)
    summary_markdown: Text
