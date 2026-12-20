from typing import Literal

from pydantic import Field, NonNegativeInt

from .common import Identifier, Record, Text, utc_now


class Event(Record):
    seq: int | None = None
    timestamp: str = Field(default_factory=utc_now)
    event_type: Text
    branch_id: Identifier | None = None
    actor_role: str | None = None
    payload: dict = Field(default_factory=dict)


class RunState(Record):
    id: Literal[1] = 1
    status: Literal[
        "IDLE", "INITIALIZING", "RUNNING", "PAUSING", "PAUSED", "PAUSED_ON_ERROR", "COMPLETED"
    ] = "IDLE"
    iteration: NonNegativeInt = 0
    started_at: str | None = None
    updated_at: str = Field(default_factory=utc_now)
    last_error_code: str | None = None
    last_error_message: str | None = None
    last_error_backend: str | None = None
    last_error_model: str | None = None
    active_branch_ids: list[Identifier] = Field(default_factory=list)
    stagnation_counter: NonNegativeInt = 0
