"""Entry point for the Belan Shi bot."""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path
from logging.handlers import TimedRotatingFileHandler

import discord
from discord import app_commands
from discord.ext import commands

import admin
import server_settings
import config

log = logging.getLogger("belan_shi")

CORE_EXTENSIONS = (
    "cogs.guild_events",
    "cogs.keys",
    "cogs.roles",
    "cogs.quiz",
)
DATABASE_EXTENSIONS = ("cogs.raids", "cogs.events")  # Only loaded when MariaDB is configured and reachable


class BelanShiBot(commands.Bot):
    db = None     # db.Database, set when the database is configured and reachable
    raids = None  # raids.service.RaidService, set by cogs.raids
    keys = None   # keygroups.service.KeyService, set by cogs.keys
    events = None  # events.service.EventService, set by cogs.events

    def __init__(self) -> None:
        # Slash commands + buttons only: no privileged intents needed.
        # (Enable Intents.members / message_content here if you add features that need them.)
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=discord.Intents.default(),
            # everyone=False stops user-supplied text (e.g. dungeon-name) from pinging @everyone
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=True, users=True),
        )
        self.startup_problems: list[str] = []  # Sent to ADMIN_USER_ID once the bot is ready
        self._ready_once = False
        self._db_watchdog: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        self.tree.on_error = self.on_tree_error

        extensions = list(CORE_EXTENSIONS)
        if config.DB_ENABLED:
            await self._connect_database()
            if self.db is not None:
                extensions += DATABASE_EXTENSIONS
        else:
            log.warning("DB_HOST/DB_USER/DB_NAME not set: /raid is disabled and /key groups are kept in memory")

        for extension in extensions:
            await self.load_extension(extension)
            log.info("Loaded extension %s", extension)

        # Where each command goes (servers.toml). /raid is expected to be missing without a database.
        missing_ok = frozenset() if self.db is not None else frozenset({"raid", "event"})
        self.startup_problems += server_settings.apply(self.tree, config.SERVER_SETTINGS, missing_ok)

        if config.SYNC_COMMANDS:
            synced = await self.tree.sync()  # Global commands
            log.info("Discord confirmed global commands: %s", _names(synced))
            # Every server in servers.toml is synced, also ones with no commands left, so removed ones disappear
            for guild_id in sorted(config.SERVER_SETTINGS.known_guild_ids()):
                try:
                    synced = await self.tree.sync(guild=discord.Object(id=guild_id))
                    log.info("Discord confirmed commands for server %s: %s", guild_id, _names(synced))
                except discord.HTTPException as e:  # e.g. the bot is not in that server
                    log.warning("Could not sync commands to server %s: %s", guild_id, e)
                    self.startup_problems.append(f"Couldn't register commands on server `{guild_id}` "
                                                 f"(listed in servers.toml): {e}")
        else:
            log.warning("SYNC_COMMANDS is off: Discord keeps whatever commands were registered before")

    async def _connect_database(self) -> None:
        """Connect and prepare the tables. On failure, run without the database instead of not starting."""
        from db import Database  # Imported lazily so the bot starts even without the DB driver installed
        db = Database()
        try:
            await db.connect()
            await db.init_schema()
        except Exception as e:
            log.exception("Could not use the database; starting without it")
            try:
                await db.close()
            except Exception:
                pass
            self.startup_problems.append(
                f"I couldn't use the database at startup (`{str(e)[:200]}`). I'm running without it: /raid is off "
                "and /key groups are kept in memory (lost on restart). Fix it, e.g. with "
                "`sudo scripts/setup-database.sh`, then restart me.")
            return
        self.db = db

    async def close(self) -> None:
        if self._db_watchdog is not None:
            self._db_watchdog.cancel()
        await super().close()
        if self.db is not None:
            await self.db.close()

    async def on_ready(self) -> None:
        log.info("%s successfully logged in with ID: %s", self.user, self.user.id)
        if self._ready_once:  # on_ready also fires after reconnects
            return
        self._ready_once = True
        problems = self.startup_problems + admin.check_guilds(self, database=self.db is not None)
        await admin.notify_admin(self, problems, "needs attention after starting")
        if self.db is not None:
            self._db_watchdog = asyncio.create_task(admin.watch_database(self, self.db))

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """Log every slash command that reaches this process (helps when Discord says "did not respond")."""
        if interaction.type is discord.InteractionType.application_command:
            log.info("Received /%s from %s in server %s", (interaction.data or {}).get("name"),
                     interaction.user, interaction.guild_id)

    async def on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.CheckFailure):  # NotRaidManager, MissingPermissions, ...
            message = str(error) or "You can't use that command."
        else:
            command = interaction.command.name if interaction.command else "unknown"
            log.error("Unhandled error in /%s", command, exc_info=error)
            message = "Something went wrong running that command. Please try again."

        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


def _names(commands: list[app_commands.AppCommand]) -> str:
    return ", ".join(f"/{c.name}" for c in commands) or "(none)"


LOG_MAX_BYTES = 20_000_000  # Safety cap per file, in case something logs in a loop


class WeeklyLogHandler(TimedRotatingFileHandler):
    """bot.log starts fresh every Monday at midnight; only last week's file is kept (at most two weeks of logs).

    A file that reaches LOG_MAX_BYTES is rotated early, so the logs never take more than about twice that.
    """

    def __init__(self, path: Path) -> None:
        # "W6" = at the end of Sunday, i.e. Monday 00:00 ("W0" would be the end of Monday)
        super().__init__(path, when="W6", backupCount=1, encoding="utf-8")

    def shouldRollover(self, record: logging.LogRecord) -> bool:
        if super().shouldRollover(record):
            return True
        return self.stream is not None and self.stream.tell() >= LOG_MAX_BYTES

    def doRollover(self) -> None:
        # Old files are named after their week, so a second rotation in the same week (the size cap) would find the
        # name taken, and Python then skips rotating. Replace the older file instead: only the latest one is kept.
        period_start = time.localtime(self.rolloverAt - self.interval)
        taken = Path(self.rotation_filename(f"{self.baseFilename}.{time.strftime(self.suffix, period_start)}"))
        taken.unlink(missing_ok=True)
        super().doRollover()


def setup_logging() -> None:
    formatter = logging.Formatter(
        "{asctime} - {levelname} - {name} - {message}", style="{", datefmt="%Y-%m-%d %H:%M:%S"
    )
    log_file = Path(__file__).with_name("bot.log")  # Next to bot.py, whichever folder the bot is started from
    for old in log_file.parent.glob("bot.log.[0-9]"):  # Left over from the old size-based rotation
        old.unlink(missing_ok=True)
    file_handler = WeeklyLogHandler(log_file)
    console_handler = logging.StreamHandler()
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in (file_handler, console_handler):
        handler.setFormatter(formatter)
        root.addHandler(handler)


def main() -> None:
    setup_logging()
    if not config.TOKEN:
        log.critical("DISCORD_TOKEN is not set. Copy .env.example to .env and fill it in.")
        sys.exit(1)
    BelanShiBot().run(config.TOKEN, log_handler=None)  # We configured logging ourselves


if __name__ == "__main__":
    main()
