from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import unquote

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def validate_uri(value: str) -> str:
    """Reject nonportable and ambiguous pointers before they enter a record."""
    if not value.startswith("capsule://"):
        raise ValueError("expected capsule:// URI")
    for part in value.removeprefix("capsule://").split("/"):
        name = unquote(part)
        if (
            not name
            or name.endswith((".", " "))
            or any(c in '/\\:*?"<>|#' or ord(c) < 32 for c in name)
        ):
            raise ValueError("invalid capsule path component")
    return value


CapsuleURI = Annotated[str, AfterValidator(validate_uri)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
Text = Annotated[str, Field(pattern=r"\S")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, validate_assignment=True)


class Timestamped(Record):
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
