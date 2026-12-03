"""Static configuration and tunables for the Belan Shi bot."""
from __future__ import annotations

import os
from typing import Final

from dotenv import load_dotenv

import server_settings

load_dotenv()

# ---------- Secrets / environment ----------
TOKEN: Final[str | None] = os.getenv("DISCORD_TOKEN")
# Discord user who gets a DM when something needs fixing (empty = nobody)
ADMIN_USER_ID: Final[int | None] = int(os.getenv("ADMIN_USER_ID", "").strip() or 0) or None
SYNC_COMMANDS: Final[bool] = os.getenv("SYNC_COMMANDS", "true").lower() in {"1", "true", "yes"}

# ---------- UI timings (seconds) ----------
DELETE_TIME: Final[int] = 10               # Auto-delete delay for short ephemeral notices
ROLE_PICKER_LIFETIME: Final[int] = 120     # How long the /roles picker stays alive
LOCK_MESSAGE_LIFETIME: Final[int] = 14_000 # How long the "Run locked!" message stays
GROUP_FULL_REMINDER_DELAY: Final[int] = 600  # DM the creator if the group fills after this long
KEY_GROUP_LIFETIME: Final[int] = 12 * 3600  # After this, a /key group's buttons are removed silently

# ---------- Key command ----------
ANY_KEY_LEVEL: Final[int] = 99  # Key levels >= this are displayed as "any"

# ---------- Quiz ----------
QUIZ_ANSWER_TIME: Final[int] = 5
QUIZ_PAUSE_TIME: Final[int] = 5
QUIZ_POINTS_PER_ANSWER: Final[int] = 1

# ---------- Database (MariaDB) ----------
# Raid features need a database. If these are not set, the bot still starts without them.
DB_HOST: Final[str | None] = os.getenv("DB_HOST")
DB_PORT: Final[int] = int(os.getenv("DB_PORT", "3306"))
DB_USER: Final[str | None] = os.getenv("DB_USER")
DB_PASSWORD: Final[str] = os.getenv("DB_PASSWORD", "")
DB_NAME: Final[str | None] = os.getenv("DB_NAME")
DB_ENABLED: Final[bool] = all((DB_HOST, DB_USER, DB_NAME))

# ---------- Raids ----------
DEFAULT_TIMEZONE: Final[str] = os.getenv("DEFAULT_TIMEZONE", "Europe/Copenhagen")  # Used until /raid setup is run
RAID_ROLLOVER_INTERVAL: Final[int] = 30  # Seconds between checks for finished/starting raids
RAID_PARTICIPANT_ROLE: Final[str] = "RaidParticipant"  # Given to everyone signed up; pinged when the raid starts
RAID_REMINDER_GRACE: Final[int] = 15 * 60  # Skip the start reminder if the bot only notices this many seconds late

# ---------- Server-specific settings (servers.toml) ----------
SERVER_SETTINGS: Final = server_settings.load()
KEY_CHANNEL_RULES: Final = SERVER_SETTINGS.key_channels   # /key only in these channels
ADMIN_IGNORED_GUILDS: Final = SERVER_SETTINGS.skip_checks  # Servers the startup checks skip


def raids_enabled_in(guild_id: int) -> bool:
    """Whether the raid feature (/raid and the RaidParticipant role) is enabled on this server."""
    return DB_ENABLED and SERVER_SETTINGS.scope_for("raid").includes(guild_id)

# ---------- Events ----------
EVENT_CREATOR_ROLE: Final[str] = "Eventer"  # Members with this role (or one set with /event config) can create events
EVENT_CHECK_INTERVAL: Final[int] = 30      # Seconds between checks for starting/finished events
EVENT_START_GRACE: Final[int] = 15 * 60    # Skip the start ping if the bot only notices this many seconds late


def events_enabled_in(guild_id: int) -> bool:
    """Whether /event (and the Eventer role) is enabled on this server."""
    return DB_ENABLED and SERVER_SETTINGS.scope_for("event").includes(guild_id)
