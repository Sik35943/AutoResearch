from typing import Literal, Self

from pydantic import Field, model_validator

from .common import CapsuleURI, Identifier, Record, Text, Timestamped

Tier = Literal["L1", "L2", "L_NEG"]
VerificationStatus = Literal["UNVERIFIED", "SANDBOX_PASSED", "CRITIC_APPROVED", "INVALIDATED"]


def card_uri(tier: Tier, card_id: str) -> str:
    directory = "L-Neg" if tier == "L_NEG" else tier
    return f"capsule://blackboard/{directory}/{card_id}.md"


class BlackboardCard(Timestamped):
    id: Identifier
    tier: Tier
    card_type: Text
    title: Text
    statement: Text
    assumptions: list[str] = Field(default_factory=list)
    scope_boundary: str = ""
    source_branch_id: Identifier | None = None
    file_uri: CapsuleURI = Field(
        default_factory=lambda data: card_uri(data["tier"], data["id"]), validate_default=True
    )
    verification_status: VerificationStatus = "UNVERIFIED"
    verification_evidence: dict = Field(default_factory=dict)
    repro_script_uri: CapsuleURI | None = None
    artifact_blob_uris: list[CapsuleURI] = Field(default_factory=list)
    provenance_backend: Text
    provenance_model: Text

    @model_validator(mode="after")
    def check_card(self) -> Self:
        if self.file_uri != card_uri(self.tier, self.id):
            raise ValueError("card URI must match tier and ID")
        if self.tier == "L2" and (
            self.verification_status != "CRITIC_APPROVED"
            or not self.verification_evidence
            or not self.repro_script_uri
        ):
            raise ValueError("L2 requires critic approval and reproducible evidence")
        if any(not uri.startswith("capsule://blobs/") for uri in self.artifact_blob_uris):
            raise ValueError("artifact URI must point into blobs/")
        return self


class WantItem(Timestamped):
    id: Identifier
    requester_branch_id: Identifier
    title: Text
    formal_gap: Text
    known_context: str = ""
    keywords: list[str] = Field(default_factory=list)
    status: Literal["OPEN", "SATISFIED", "CLOSED"] = "OPEN"
    satisfied_by_card_id: Identifier | None = None
    file_uri: CapsuleURI = Field(
        default_factory=lambda data: f"capsule://blackboard/want_list/{data['id']}.md",
        validate_default=True,
    )

    @model_validator(mode="after")
    def check_uri(self) -> Self:
        if self.file_uri != f"capsule://blackboard/want_list/{self.id}.md":
            raise ValueError("want URI must match ID")
        return self


class DependencyEdge(Record):
    card_id: Identifier
    depends_on_id: Identifier
    relation: Literal["USES", "EXTENDS", "REFUTES", "SALVAGED_FROM"] = "USES"

    @model_validator(mode="after")
    def distinct_ends(self) -> Self:
        if self.card_id == self.depends_on_id:
            raise ValueError("a card cannot depend on itself")
        return self
