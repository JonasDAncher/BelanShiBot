"""Where /key groups live: in MariaDB, or in memory when the database isn't available."""
from __future__ import annotations

import copy
import itertools
from datetime import datetime, timezone

from models import KeyGroup, KeySignup, Role

UTC = timezone.utc


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None)


def _aware(value: datetime | None) -> datetime | None:
    return None if value is None else value.replace(tzinfo=UTC)


class MemoryKeyStore:
    """Keeps groups in memory. Used when the database is unavailable; groups are lost on restart."""
    persistent = False

    def __init__(self) -> None:
        self._groups: dict[int, KeyGroup] = {}
        # Start far away from database ids, so a button of a lost in-memory group never matches a saved one
        self._ids = itertools.count(int(datetime.now(UTC).timestamp() * 1000))

    async def create(self, group: KeyGroup) -> int:
        group.id = next(self._ids)
        self._groups[group.id] = copy.deepcopy(group)
        return group.id

    async def get(self, group_id: int) -> KeyGroup | None:
        group = self._groups.get(group_id)
        return copy.deepcopy(group) if group else None

    async def save(self, group: KeyGroup) -> None:
        if group.id in self._groups:
            self._groups[group.id] = copy.deepcopy(group)

    async def delete(self, group_id: int) -> None:
        self._groups.pop(group_id, None)

    async def created_before(self, moment: datetime) -> list[KeyGroup]:
        return [copy.deepcopy(g) for g in self._groups.values() if g.created_at <= moment]

    async def old_format_groups(self) -> list[KeyGroup]:
        return [copy.deepcopy(g) for g in self._groups.values() if not g.layout_v2]

    async def lock_messages_before(self, moment: datetime) -> list[KeyGroup]:
        return [copy.deepcopy(g) for g in self._groups.values()
                if g.lock_message_id is not None and g.lock_message_at is not None and g.lock_message_at <= moment]


class DbKeyStore:
    """Keeps groups in MariaDB, so they survive restarts and crashes."""
    persistent = True

    def __init__(self, db) -> None:
        self.db = db

    async def create(self, group: KeyGroup) -> int:
        _, group_id = await self.db.execute(
            "INSERT INTO key_groups (guild_id, channel_id, message_id, creator_id, creator_name, dungeon_name, "
            "key_level, time_text, flavor_text, tank_reserved, healer_reserved, dps_reserved, locked, created_at, "
            "layout_v2, ping_text) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (group.guild_id, group.channel_id, group.message_id, group.creator_id, group.creator_name[:64],
             group.dungeon_name, group.key_level, group.time, group.flavor_text[:300], group.tank_reserved,
             group.healer_reserved, group.dps_reserved, group.locked, _naive(group.created_at),
             group.layout_v2, group.ping_text[:600] if group.ping_text else None),
        )
        group.id = group_id
        return group_id

    async def get(self, group_id: int) -> KeyGroup | None:
        row = await self.db.fetchone("SELECT * FROM key_groups WHERE id = %s", (group_id,))
        if row is None:
            return None
        group = _group_from_row(row)
        for s in await self.db.fetchall(
                "SELECT user_id, role, display_name, signed_at FROM key_signups WHERE group_id = %s", (group_id,)):
            group.signups.append(KeySignup(s["user_id"], Role[s["role"]], s["display_name"], _aware(s["signed_at"])))
        group.flex_users = {r["user_id"] for r in await self.db.fetchall(
            "SELECT user_id FROM key_flex WHERE group_id = %s", (group_id,))}
        return group

    async def save(self, group: KeyGroup) -> None:
        """Write the whole group in one transaction: either all of a click is saved, or none of it."""
        async with self.db.transaction() as cur:
            await cur.execute(
                "UPDATE key_groups SET message_id = %s, locked = %s, lock_message_id = %s, lock_message_at = %s, "
                "ping_text = %s WHERE id = %s",
                (group.message_id, group.locked, group.lock_message_id,
                 _naive(group.lock_message_at) if group.lock_message_at else None,
                 group.ping_text[:600] if group.ping_text else None, group.id),
            )
            await cur.execute("DELETE FROM key_signups WHERE group_id = %s", (group.id,))
            for s in group.signups:
                await cur.execute(
                    "INSERT INTO key_signups (group_id, user_id, role, display_name, signed_at) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (group.id, s.user_id, s.role.name, s.name[:64], _naive(s.signed_at)),
                )
            await cur.execute("DELETE FROM key_flex WHERE group_id = %s", (group.id,))
            for user_id in group.flex_users:
                await cur.execute("INSERT INTO key_flex (group_id, user_id) VALUES (%s, %s)", (group.id, user_id))

    async def delete(self, group_id: int) -> None:
        await self.db.execute("DELETE FROM key_groups WHERE id = %s", (group_id,))  # Sign-ups/flex cascade

    async def created_before(self, moment: datetime) -> list[KeyGroup]:
        rows = await self.db.fetchall("SELECT * FROM key_groups WHERE created_at <= %s", (_naive(moment),))
        return [_group_from_row(r) for r in rows]

    async def old_format_groups(self) -> list[KeyGroup]:
        rows = await self.db.fetchall("SELECT * FROM key_groups WHERE layout_v2 = 0")
        return [_group_from_row(r) for r in rows]

    async def lock_messages_before(self, moment: datetime) -> list[KeyGroup]:
        rows = await self.db.fetchall(
            "SELECT * FROM key_groups WHERE lock_message_id IS NOT NULL AND lock_message_at <= %s", (_naive(moment),))
        return [_group_from_row(r) for r in rows]


def _group_from_row(row: dict) -> KeyGroup:
    return KeyGroup(
        id=row["id"], guild_id=row["guild_id"], channel_id=row["channel_id"], message_id=row["message_id"],
        creator_id=row["creator_id"], creator_name=row["creator_name"], dungeon_name=row["dungeon_name"],
        key_level=row["key_level"], time=row["time_text"], flavor_text=row["flavor_text"],
        tank_reserved=bool(row["tank_reserved"]), healer_reserved=bool(row["healer_reserved"]),
        dps_reserved=row["dps_reserved"], locked=bool(row["locked"]), lock_message_id=row["lock_message_id"],
        lock_message_at=_aware(row["lock_message_at"]), created_at=_aware(row["created_at"]),
        layout_v2=bool(row.get("layout_v2", 0)), ping_text=row.get("ping_text"),
    )
