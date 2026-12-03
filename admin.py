"""Problems an admin has to fix: collected at startup, sent as one DM to ADMIN_USER_ID; database watchdog."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import discord

import config
from models import ROLE_NAMES

log = logging.getLogger(__name__)

UTC = timezone.utc
DB_OUTAGE_ALERT_AFTER = timedelta(minutes=30)
DB_CHECK_INTERVAL = 60  # Seconds
DB_CHECK_TIMEOUT = 15   # Seconds


async def notify_admin(bot: discord.Client, problems: list[str], title: str) -> None:
    """Send all problems in one DM. Does nothing without problems or without ADMIN_USER_ID."""
    if not problems:
        return
    for problem in problems:
        log.warning("Admin attention needed: %s", problem)
    if config.ADMIN_USER_ID is None:
        log.warning("ADMIN_USER_ID is not set, so nobody was sent a DM about this")
        return
    text = f"⚠️ **Belan Shi Bot: {title}**\n" + "\n".join(f"• {p}" for p in problems)
    if len(text) > 2000:
        text = text[:1990] + "\n…"
    try:
        user = bot.get_user(config.ADMIN_USER_ID) or await bot.fetch_user(config.ADMIN_USER_ID)
        await user.send(text)
        log.info("Sent the admin a DM about %s problem(s)", len(problems))
    except discord.HTTPException as e:
        log.error("Could not DM the admin (%s): %s", config.ADMIN_USER_ID, e)


def check_guilds(bot: discord.Client, *, database: bool) -> list[str]:
    """Permission and role-order problems on the servers the bot is in."""
    problems: list[str] = []
    for guild in bot.guilds:
        me = guild.me
        if me is None or guild.id in config.ADMIN_IGNORED_GUILDS:
            continue
        perms = me.guild_permissions
        where = f"**{guild.name}** (`{guild.id}`)"
        if not perms.manage_roles:
            problems.append(f"{where}: I'm missing **Manage Roles**, so I can't create or hand out the "
                            "Tank/Healer/DPS roles" + (" or RaidParticipant" if database else "") + ".")
        else:
            for name in ROLE_NAMES:
                role = discord.utils.get(guild.roles, name=name)
                if role is not None and not role.is_assignable():
                    problems.append(f"{where}: the `{name}` role is above my own role, so /roles can't give it "
                                    "out. Move my role above it in Server Settings → Roles.")
            if database and config.raids_enabled_in(guild.id):
                role = discord.utils.get(guild.roles, name=config.RAID_PARTICIPANT_ROLE)
                if role is not None and not role.is_assignable():
                    problems.append(f"{where}: `{config.RAID_PARTICIPANT_ROLE}` is above my own role, so raid "
                                    "sign-ups can't get it. Move my role above it in Server Settings → Roles.")
        for name in ROLE_NAMES:
            role = discord.utils.get(guild.roles, name=name)
            if role is not None and not role.mentionable and not perms.mention_everyone:
                problems.append(f"{where}: `{name}` isn't mentionable and I can't mention all roles, so /key "
                                f"pings for {name} won't notify anyone.")
        rule = config.KEY_CHANNEL_RULES.get(guild.id)
        if rule is not None:
            channel = guild.get_channel(rule.channel_id)
            if channel is None:
                problems.append(f"{where}: the /key channel (`{rule.channel_id}`) in config.py doesn't exist "
                                "(or I can't see it).")
            else:
                cp = channel.permissions_for(me)
                missing = [label for label, ok in (("View Channel", cp.view_channel),
                                                   ("Send Messages", cp.send_messages),
                                                   ("Embed Links", cp.embed_links)) if not ok]
                if missing:
                    problems.append(f"{where}: in {channel.mention} I'm missing {', '.join(missing)}, so /key "
                                    "can't post there.")
    return problems


async def watch_database(bot: discord.Client, db) -> None:
    """Runs forever: one DM if the database has been unusable for 30 minutes (once per bot process)."""
    failing_since: datetime | None = None
    alerted = False
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            await asyncio.wait_for(db.fetchone("SELECT 1"), timeout=DB_CHECK_TIMEOUT)
            if failing_since is not None:
                log.info("Database is reachable again")
            failing_since = None
        except Exception as e:  # Connection refused, timeouts, auth errors, ...
            now = datetime.now(UTC)
            if failing_since is None:
                failing_since = now
                log.warning("Database check failed: %s", e)
            if not alerted and now - failing_since >= DB_OUTAGE_ALERT_AFTER:
                alerted = True
                await notify_admin(bot, [
                    f"The database has been unusable since {discord.utils.format_dt(failing_since)} "
                    f"(last error: `{str(e)[:200]}`). /raid and saving /key groups don't work until it's back. "
                    "Check MariaDB on the bot server (`systemctl status mariadb`)."
                ], "database problem")
        await asyncio.sleep(DB_CHECK_INTERVAL)
