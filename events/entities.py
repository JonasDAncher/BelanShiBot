"""Plain data types and the sign-up rule for /event."""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

UTC = timezone.utc


def as_utc(value: datetime) -> datetime:
    """MariaDB DATETIME columns hold naive UTC; attach the zone when reading."""
    return value.replace(tzinfo=UTC)


class Attendance(enum.Enum):
    ATTENDING = "Attending"
    TENTATIVE = "Tentative"


class EventStatus(enum.Enum):
    ACTIVE = enum.auto()
    ENDED = enum.auto()
    CANCELLED = enum.auto()


@dataclass
class EventDraft:
    """What the creator filled in."""
    title: str
    description: str
    start_at: datetime
    end_at: datetime


@dataclass
class Event:
    id: int
    guild_id: int
    channel_id: int
    message_id: int | None
    title: str
    description: str
    start_at: datetime
    end_at: datetime
    timezone: str
    status: EventStatus
    started: bool
    created_by: int
    creator_name: str

    @property
    def duration_minutes(self) -> int:
        return int((self.end_at - self.start_at).total_seconds() // 60)

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Event":
        return cls(
            id=row["id"], guild_id=row["guild_id"], channel_id=row["channel_id"], message_id=row["message_id"],
            title=row["title"], description=row["description"], start_at=as_utc(row["start_at"]),
            end_at=as_utc(row["end_at"]), timezone=row["timezone"], status=EventStatus[row["status"]],
            started=bool(row["started"]), created_by=row["created_by"], creator_name=row["creator_name"],
        )


@dataclass(frozen=True)
class EventSignup:
    user_id: int
    attendance: Attendance
    display_name: str
    signed_at: datetime


class SignupStatus(enum.Enum):
    JOINED = enum.auto()
    SWAPPED = enum.auto()
    LEFT = enum.auto()
    OVER = enum.auto()     # The event has ended or was cancelled
    STALE = enum.auto()    # The clicked message isn't the event's sign-up any more
    MISSING = enum.auto()  # Deleted


@dataclass
class SignupResult:
    status: SignupStatus
    event: Event | None = None
    signups: list[EventSignup] = field(default_factory=list)


def decide(current: Attendance | None, clicked: Attendance) -> SignupStatus:
    """Clicking your own choice removes you; the other one switches you."""
    if current is clicked:
        return SignupStatus.LEFT
    return SignupStatus.SWAPPED if current is not None else SignupStatus.JOINED
