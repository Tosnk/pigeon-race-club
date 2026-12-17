"""Event models for POST /events and the dedup key of each event.

The wire format is fixed by the brief. Validation is strict on required fields and
lenient on extra ones (a newer timer firmware may add fields; we keep them in the raw
payload).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Annotated, Literal, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, field_validator


def _utc(v: datetime) -> datetime:
    # ISO 8601 UTC per the brief. A naive timestamp is read as UTC, an offset is honoured.
    if v.tzinfo is None:
        return v.replace(tzinfo=timezone.utc)
    return v.astimezone(timezone.utc)


UTCDateTime = Annotated[datetime, AfterValidator(_utc)]


class _Base(BaseModel):
    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)


class Entry(_Base):
    ring: str = Field(min_length=1)
    loft_id: str = Field(min_length=1)

    @field_validator("loft_id", mode="before")
    @classmethod
    def _loft_str(cls, v):
        return str(v)


class RaceEvent(_Base):
    type: Literal["race"]
    race_id: str = Field(min_length=1)
    release_at: UTCDateTime
    entries: list[Entry]
    distances_m: dict[str, float]


    @field_validator("distances_m", mode="before")
    @classmethod
    def _keys_str(cls, v):
        return {str(k): val for k, val in v.items()} if isinstance(v, dict) else v


class _TimerEvent(_Base):
    timer_id: str = Field(min_length=1)
    seq: int
    clock: UTCDateTime


    @field_validator("timer_id", mode="before")
    @classmethod
    def _timer_str(cls, v):
        return str(v)


class ArrivalEvent(_TimerEvent):
    type: Literal["arrival"]
    race_id: str = Field(min_length=1)
    ring: str = Field(min_length=1)


class PowerOnEvent(_TimerEvent):
    type: Literal["power_on"]


class ClockCheckEvent(_TimerEvent):
    type: Literal["clock_check"]
    true_time: UTCDateTime



class RingReplacedEvent(_Base):
    type: Literal["ring_replaced"]
    old_ring: str = Field(min_length=1)
    new_ring: str = Field(min_length=1)


Event = Annotated[
    Union[RaceEvent, ArrivalEvent, PowerOnEvent, ClockCheckEvent, RingReplacedEvent],
    Field(discriminator="type"),
]
EventAdapter: TypeAdapter[Event] = TypeAdapter(Event)

TIMER_TYPES = ("arrival", "power_on", "clock_check")


def dedup_key(ev) -> str:
    """Identity of an event for idempotent storage.

    * Timer events: (timer_id, seq) is unique per the brief, regardless of type.
    * ring_replaced: the pair (old, new). Re-sending it is the same fact.
    * race: race_id + content hash. A retry of the same race is a duplicate; a corrected
      race (club fixes a distance) is a new version, and the latest received wins.
    """
    if ev.type in TIMER_TYPES:
        return f"timer:{ev.timer_id}:{ev.seq}"
    if ev.type == "ring_replaced":
        return f"ring:{ev.old_ring}->{ev.new_ring}"
    canon = json.dumps(ev.model_dump(mode="json"), sort_keys=True)
    return f"race:{ev.race_id}:{hashlib.sha256(canon.encode()).hexdigest()[:16]}"
