"""All SQL for /event."""
from __future__ import annotations

from datetime import datetime

import config
from db import Database
from events.entities import (
    UTC, Attendance, Event, EventDraft, EventSignup, EventStatus, SignupResult, SignupStatus, as_utc, decide,
)


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None)


def _signup(row: dict) -> EventSignup:
    return EventSignup(row["user_id"], Attendance[row["status"]], row["display_name"], as_utc(row["signed_at"]))


class EventRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ---------- Server settings ----------
    async def timezone(self, guild_id: int) -> str:
        """The time zone set with /raid setup, else the default."""
        row = await self.db.fetchone("SELECT timezone FROM guild_settings WHERE guild_id = %s", (guild_id,))
        return row["timezone"] if row else config.DEFAULT_TIMEZONE

    async def creator_role(self, guild_id: int) -> int | None:
        """The role set with /event config (None = only admins can create events)."""
        row = await self.db.fetchone("SELECT creator_role_id FROM event_settings WHERE guild_id = %s", (guild_id,))
        return row["creator_role_id"] if row else None

    async def set_creator_role(self, guild_id: int, role_id: int | None) -> None:
        await self.db.execute(
            "INSERT INTO event_settings (guild_id, creator_role_id) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE creator_role_id = VALUES(creator_role_id)", (guild_id, role_id))

    # ---------- Events ----------
    async def create(self, *, guild_id: int, channel_id: int, timezone: str, draft: EventDraft,
                     user_id: int, creator_name: str) -> int:
        _, event_id = await self.db.execute(
            "INSERT INTO events (guild_id, channel_id, title, description, start_at, end_at, timezone, "
            "created_by, creator_name, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, UTC_TIMESTAMP())",
            (guild_id, channel_id, draft.title, draft.description, _naive(draft.start_at), _naive(draft.end_at),
             timezone, user_id, creator_name[:64]),
        )
        return event_id

    async def update(self, event_id: int, draft: EventDraft, *, restart: bool) -> None:
        """Edits keep the sign-ups. `restart`: moved to a later start, so its start is handled (and pinged) again."""
        await self.db.execute(
            "UPDATE events SET title = %s, description = %s, start_at = %s, end_at = %s, "
            "started = IF(%s, 0, started) WHERE id = %s",
            (draft.title, draft.description, _naive(draft.start_at), _naive(draft.end_at), restart, event_id),
        )

    async def get(self, event_id: int, guild_id: int | None = None) -> Event | None:
        sql, args = "SELECT * FROM events WHERE id = %s", [event_id]
        if guild_id is not None:
            sql, args = sql + " AND guild_id = %s", [event_id, guild_id]
        row = await self.db.fetchone(sql, args)
        return Event.from_row(row) if row else None

    async def set_message_id(self, event_id: int, message_id: int) -> None:
        await self.db.execute("UPDATE events SET message_id = %s WHERE id = %s", (message_id, event_id))

    async def set_status(self, event_id: int, status: EventStatus) -> bool:
        """Move an ACTIVE event to ENDED/CANCELLED. False if it wasn't active any more."""
        rowcount, _ = await self.db.execute(
            "UPDATE events SET status = %s WHERE id = %s AND status = 'ACTIVE'", (status.name, event_id))
        return rowcount > 0

    async def delete(self, event_id: int) -> None:
        await self.db.execute("DELETE FROM events WHERE id = %s", (event_id,))  # Sign-ups go with it

    async def active(self) -> list[Event]:
        rows = await self.db.fetchall("SELECT * FROM events WHERE status = 'ACTIVE' ORDER BY id")
        return [Event.from_row(r) for r in rows]

    # ---------- Start / end ----------
    async def started_unannounced(self, now: datetime) -> list[Event]:
        rows = await self.db.fetchall(
            "SELECT * FROM events WHERE status = 'ACTIVE' AND started = 0 AND start_at <= %s AND end_at > %s",
            (_naive(now), _naive(now)),
        )
        return [Event.from_row(r) for r in rows]

    async def claim_start(self, event_id: int) -> bool:
        """Mark the start as handled. False if it already was (so it only happens once)."""
        rowcount, _ = await self.db.execute("UPDATE events SET started = 1 WHERE id = %s AND started = 0", (event_id,))
        return rowcount > 0

    async def finished(self, now: datetime) -> list[Event]:
        rows = await self.db.fetchall(
            "SELECT * FROM events WHERE status = 'ACTIVE' AND end_at <= %s", (_naive(now),))
        return [Event.from_row(r) for r in rows]

    # ---------- Sign-ups ----------
    async def signups(self, event_id: int) -> list[EventSignup]:
        rows = await self.db.fetchall(
            "SELECT user_id, status, display_name, signed_at FROM event_signups WHERE event_id = %s "
            "ORDER BY signed_at, user_id", (event_id,))
        return [_signup(r) for r in rows]

    async def rename_signups(self, event_id: int, names: dict[int, str]) -> None:
        for user_id, name in names.items():
            await self.db.execute("UPDATE event_signups SET display_name = %s WHERE event_id = %s AND user_id = %s",
                                  (name[:64], event_id, user_id))

    async def toggle(self, event_id: int, message_id: int, user_id: int, display_name: str,
                     clicked: Attendance) -> SignupResult:
        """Join/leave/switch atomically: the event's row is locked while a click is processed."""
        async with self.db.transaction() as cur:
            await cur.execute("SELECT * FROM events WHERE id = %s FOR UPDATE", (event_id,))
            row = await cur.fetchone()
            if row is None:
                return SignupResult(SignupStatus.MISSING)
            event = Event.from_row(row)
            if event.message_id != message_id:
                return SignupResult(SignupStatus.STALE, event)
            if event.status is not EventStatus.ACTIVE:
                return SignupResult(SignupStatus.OVER, event)

            await cur.execute("SELECT user_id, status, display_name, signed_at FROM event_signups "
                              "WHERE event_id = %s ORDER BY signed_at, user_id", (event_id,))
            signups = [_signup(r) for r in await cur.fetchall()]
            current = next((s.attendance for s in signups if s.user_id == user_id), None)
            status = decide(current, clicked)
            if status is SignupStatus.LEFT:
                await cur.execute("DELETE FROM event_signups WHERE event_id = %s AND user_id = %s", (event_id, user_id))
            elif status is SignupStatus.JOINED:
                await cur.execute(
                    "INSERT INTO event_signups (event_id, user_id, status, display_name, signed_at) "
                    "VALUES (%s, %s, %s, %s, UTC_TIMESTAMP(6))", (event_id, user_id, clicked.name, display_name[:64]))
            else:  # Switching keeps your place in the order you signed up
                await cur.execute(
                    "UPDATE event_signups SET status = %s, display_name = %s WHERE event_id = %s AND user_id = %s",
                    (clicked.name, display_name[:64], event_id, user_id))
            await cur.execute("SELECT user_id, status, display_name, signed_at FROM event_signups "
                              "WHERE event_id = %s ORDER BY signed_at, user_id", (event_id,))
            return SignupResult(status, event, [_signup(r) for r in await cur.fetchall()])
