"""The /key command: post a Mythic+ group people join with buttons."""
import logging
from datetime import datetime, timezone
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import KEY_CHANNEL_RULES
from content import MYTHIC_PLUS_DUNGEONS
from keygroups.service import KeyService
from keygroups.store import DbKeyStore, MemoryKeyStore
from models import KeyGroup
from utils import display_name, ensure_roles, send_temp
from views.key_signup import FlexOffButton, KeyButton

log = logging.getLogger(__name__)


def dungeon_choices(current: str) -> list[app_commands.Choice[str]]:
    """Season dungeons matching what's typed (name or alias). What's typed can always be used as-is."""
    text = current.strip()
    needle = text.lower()
    matches = [
        name for name, aliases in MYTHIC_PLUS_DUNGEONS.items()
        if not needle or needle in name.lower() or any(alias.startswith(needle) for alias in aliases)
    ]
    choices = [app_commands.Choice(name=name, value=name) for name in matches]
    if text and text.lower() not in (name.lower() for name in matches):
        choices.insert(0, app_commands.Choice(name=f'Use "{text}"'[:100], value=text[:60]))
    return choices[:25]


KEY_RENAMES = {"dungeon_name": "dungeon-name", "key_level": "key-level", "dps": "missing-dps"}
KEY_DESCRIPTIONS = {
    "dungeon_name": "Pick a dungeon or type any name. Leave empty for any dungeon",
    "key_level": "Level of the key. Leave empty (or 99+) for any key level",
    "tank": "Do you need a tank? 1 = yes, 0 = no",
    "healer": "Do you need a healer? 1 = yes, 0 = no",
    "dps": "How many DPS are you missing? (0-3)",
    "time": "At a specific time?",
}


class Keys(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        db = getattr(bot, "db", None)
        self.service = KeyService(bot, DbKeyStore(db) if db is not None else MemoryKeyStore())

    async def cog_load(self) -> None:
        self.bot.keys = self.service
        self.bot.add_dynamic_items(KeyButton, FlexOffButton)  # Buttons keep working after a restart
        if not self.service.store.persistent:
            log.warning("No database: /key groups are kept in memory and lost on restart")
        self.housekeeping_loop.start()

    async def cog_unload(self) -> None:
        self.housekeeping_loop.cancel()
        self.bot.remove_dynamic_items(KeyButton, FlexOffButton)

    @tasks.loop(minutes=5)
    async def housekeeping_loop(self) -> None:
        try:
            await self.service.housekeeping()
        except Exception:
            log.exception("Key group housekeeping failed")

    @housekeeping_loop.before_loop
    async def _before_housekeeping(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="key", description="Create a group people can join using buttons")
    @app_commands.guild_only()
    @app_commands.rename(**KEY_RENAMES)
    @app_commands.describe(**KEY_DESCRIPTIONS)
    async def key(
        self,
        interaction: discord.Interaction,
        dungeon_name: Optional[app_commands.Range[str, 1, 60]] = None,
        key_level: Optional[app_commands.Range[int, 0, 999]] = None,
        tank: app_commands.Range[int, 0, 1] = 1,
        healer: app_commands.Range[int, 0, 1] = 1,
        dps: app_commands.Range[int, 0, 3] = 3,
        time: Optional[app_commands.Range[str, 1, 30]] = None,
    ) -> None:
        await self._create(interaction, dungeon_name, key_level, tank, healer, dps, time, layout_v2=False)

    @app_commands.command(name="keytest", description="Like /key, in Discord's newer message format (testing)")
    @app_commands.guild_only()
    @app_commands.rename(**KEY_RENAMES)
    @app_commands.describe(**KEY_DESCRIPTIONS)
    async def keytest(
        self,
        interaction: discord.Interaction,
        dungeon_name: Optional[app_commands.Range[str, 1, 60]] = None,
        key_level: Optional[app_commands.Range[int, 0, 999]] = None,
        tank: app_commands.Range[int, 0, 1] = 1,
        healer: app_commands.Range[int, 0, 1] = 1,
        dps: app_commands.Range[int, 0, 3] = 3,
        time: Optional[app_commands.Range[str, 1, 30]] = None,
    ) -> None:
        await self._create(interaction, dungeon_name, key_level, tank, healer, dps, time, layout_v2=True)

    async def _create(self, interaction: discord.Interaction, dungeon_name: str | None, key_level: int | None,
                      tank: int, healer: int, dps: int, time: str | None, *, layout_v2: bool) -> None:
        rule = KEY_CHANNEL_RULES.get(interaction.guild_id)
        if rule is not None and interaction.channel_id != rule.channel_id:
            await send_temp(interaction, rule.wrong_channel_message)
            return

        try:
            roles = await ensure_roles(interaction.guild)
        except discord.HTTPException:
            log.exception("Could not create the ping roles in %s", interaction.guild.name)
            await send_temp(
                interaction,
                "I couldn't create the `Tank`, `Healer` & `DPS` roles. "
                "Please give me the **Manage Roles** permission, or create them manually.",
                seconds=60,
            )
            return

        group = KeyGroup.create(
            guild_id=interaction.guild_id, channel_id=interaction.channel_id, creator_id=interaction.user.id,
            creator_name=display_name(interaction.user), dungeon_name=dungeon_name, key_level=key_level, time=time,
            tank=tank, healer=healer, dps=dps, now=datetime.now(timezone.utc),
        )
        group.layout_v2 = layout_v2
        await self.service.post(interaction, group, roles)
        log.info(
            "NEW KEY #%s: server=%s user=%s dungeon_name=%s key_level=%s tank=%s healer=%s dps=%s time=%s",
            group.id, interaction.guild.name, interaction.user.name, group.dungeon_name, group.key_level,
            tank, healer, dps, time,
        )

    @key.autocomplete("dungeon_name")
    async def _dungeon_autocomplete(self, interaction: discord.Interaction, current: str):
        return dungeon_choices(current)

    @keytest.autocomplete("dungeon_name")
    async def _dungeon_autocomplete_test(self, interaction: discord.Interaction, current: str):
        return dungeon_choices(current)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Keys(bot))
