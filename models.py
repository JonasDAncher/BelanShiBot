"""Pure state and rules for a /key group. No Discord or database calls happen here."""
from __future__ import annotations

import enum
import random
from dataclasses import dataclass, field
from datetime import datetime

from config import ANY_KEY_LEVEL
from content import FLAVOR_TEXTS

DPS_SLOTS = 3


class Role(enum.Enum):
    TANK = "Tank"
    HEALER = "Healer"
    DPS = "DPS"

    @property
    def full_message(self) -> str:
        return "DPS spots taken, sorry." if self is Role.DPS else f"{self.value} spot taken, sorry."


ROLE_NAMES: tuple[str, ...] = tuple(role.value for role in Role)


class ClickResult(enum.Enum):
    JOINED = enum.auto()        # Signed up (regular, or a first Flex role)
    SWAPPED = enum.auto()       # Regular sign-up for this role; other roles dropped
    LEFT = enum.auto()          # No roles left
    FLEX_ADDED = enum.auto()    # Flex mode: role added
    FLEX_REMOVED = enum.auto()  # Flex mode: role removed (still holds others)
    FULL = enum.auto()          # No free slot (and nobody that can be bumped)
    RESERVED = enum.auto()      # The creator reserved this role
    LOCKED = enum.auto()        # The run is locked


@dataclass(frozen=True)
class ClickOutcome:
    result: ClickResult
    role: Role
    bumped: int | None = None  # User whose Flex spot was taken by this sign-up


@dataclass
class KeySignup:
    """One person in one role's slot. A person holding 2+ roles is shown as Flex."""
    user_id: int
    role: Role
    name: str
    signed_at: datetime


@dataclass
class KeyGroup:
    guild_id: int
    channel_id: int
    creator_id: int
    creator_name: str
    dungeon_name: str | None  # None = any dungeon
    key_level: int | None     # None = any level
    time: str | None
    flavor_text: str
    tank_reserved: bool
    healer_reserved: bool
    dps_reserved: int
    created_at: datetime
    id: int | None = None
    message_id: int | None = None
    locked: bool = False
    lock_message_id: int | None = None
    lock_message_at: datetime | None = None
    signups: list[KeySignup] = field(default_factory=list)
    flex_users: set[int] = field(default_factory=set)  # Users with Flex mode switched on
    layout_v2: bool = True          # False only for groups posted as embeds before the switch (retired at startup)
    ping_text: str | None = None    # The "X wants to run ... They need ..." line (part of the body in that format)

    @classmethod
    def create(cls, *, guild_id: int, channel_id: int, creator_id: int, creator_name: str,
               dungeon_name: str | None, key_level: int | None, time: str | None,
               tank: int, healer: int, dps: int, now: datetime) -> "KeyGroup":
        """`tank`, `healer` and `dps` are how many of each role are still *needed*."""
        return cls(
            guild_id=guild_id, channel_id=channel_id, creator_id=creator_id, creator_name=creator_name,
            dungeon_name=dungeon_name.strip() if dungeon_name and dungeon_name.strip() else None,
            key_level=key_level, time=time, flavor_text=random.choice(FLAVOR_TEXTS),
            tank_reserved=tank == 0, healer_reserved=healer == 0, dps_reserved=DPS_SLOTS - dps,
            created_at=now,
        )

    # ---------- Display helpers ----------
    @property
    def any_dungeon(self) -> bool:
        return self.dungeon_name is None or self.dungeon_name.lower() == "any"

    @property
    def any_level(self) -> bool:
        return self.key_level is None or self.key_level >= ANY_KEY_LEVEL

    @property
    def label(self) -> str:
        """Plain text, e.g. 'Iron Docks +12 at 20:00' or 'any dungeon +any'."""
        dungeon = "any dungeon" if self.any_dungeon else self.dungeon_name
        level = "any" if self.any_level else self.key_level
        at = f" at {self.time}" if self.time else ""
        return f"{dungeon} +{level}{at}"

    @property
    def dps_needed(self) -> int:
        return DPS_SLOTS - self.dps_reserved

    # ---------- Slots ----------
    def capacity(self, role: Role) -> int:
        if role is Role.TANK:
            return 0 if self.tank_reserved else 1
        if role is Role.HEALER:
            return 0 if self.healer_reserved else 1
        return DPS_SLOTS - self.dps_reserved

    def holders(self, role: Role) -> list[KeySignup]:
        """The people in this role's slots, first come first."""
        return sorted((s for s in self.signups if s.role is role), key=lambda s: (s.signed_at, s.user_id))

    def roles_of(self, user_id: int) -> set[Role]:
        return {s.role for s in self.signups if s.user_id == user_id}

    def is_flex(self, user_id: int) -> bool:
        return len(self.roles_of(user_id)) >= 2

    def is_full(self, role: Role) -> bool:
        """No free slot in this role (reserved counts as full)."""
        return len(self.holders(role)) >= self.capacity(role)

    def is_group_full(self) -> bool:
        """Every open slot is taken, each by a different person."""
        slots = sum(self.capacity(role) for role in Role)
        return len(self.signups) == slots and len({s.user_id for s in self.signups}) == slots

    # ---------- Sign-up rules ----------
    def toggle_flex(self, user_id: int) -> bool:
        """Switch Flex mode for a user. Returns the new state."""
        if user_id in self.flex_users:
            self.flex_users.discard(user_id)
            return False
        self.flex_users.add(user_id)
        return True

    def click(self, user_id: int, name: str, role: Role, now: datetime) -> ClickOutcome:
        """A role button press. Must be applied strictly one click at a time per group."""
        if self.locked:
            return ClickOutcome(ClickResult.LOCKED, role)
        if self.capacity(role) == 0:
            return ClickOutcome(ClickResult.RESERVED, role)
        for signup in self.signups:  # Keep names current
            if signup.user_id == user_id:
                signup.name = name
        mine = self.roles_of(user_id)

        if user_id in self.flex_users:
            if role in mine:  # Flex mode: clicking a role you hold removes it
                self._remove(user_id, role)
                return ClickOutcome(ClickResult.LEFT if len(mine) == 1 else ClickResult.FLEX_REMOVED, role)
            if self.is_full(role):  # Flex never takes a spot from anyone
                return ClickOutcome(ClickResult.FULL, role)
            self.signups.append(KeySignup(user_id, role, name, now))
            return ClickOutcome(ClickResult.FLEX_ADDED if mine else ClickResult.JOINED, role)

        # Regular sign-up: you end up in exactly this role
        if mine == {role}:
            self._remove(user_id, role)
            return ClickOutcome(ClickResult.LEFT, role)
        bumped = None
        if role not in mine and self.is_full(role):
            # Take the slot of a Flex player (someone with 2+ roles); last to join that role loses it first.
            # Someone holding a single role is never bumped, so a Flex sign-up always keeps one spot.
            flexers = [s for s in self.holders(role) if len(self.roles_of(s.user_id)) >= 2]
            if not flexers:
                return ClickOutcome(ClickResult.FULL, role)
            victim = flexers[-1]
            self._remove(victim.user_id, role)
            bumped = victim.user_id
        for other in mine - {role}:
            self._remove(user_id, other)
        if role not in mine:
            self.signups.append(KeySignup(user_id, role, name, now))
        return ClickOutcome(ClickResult.SWAPPED if mine else ClickResult.JOINED, role, bumped)

    def _remove(self, user_id: int, role: Role) -> None:
        self.signups = [s for s in self.signups if not (s.user_id == user_id and s.role is role)]
