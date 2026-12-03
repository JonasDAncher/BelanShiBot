"""The /event command group, and the background task that handles events starting and ending."""
import logging
from datetime import datetime
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
from events.entities import UTC
from events.permissions import event_creator_only
from events.repository import EventRepository
from events.service import EventService
from utils import display_name, ensure_event_role, send_temp
from views.event import EventOptionsButton, EventSignupButton
from views.event_builder import EventBuilderState, EventBuilderView

log = logging.getLogger(__name__)


@app_commands.guild_only()
class Events(commands.GroupCog, group_name="event", group_description="One-off events people sign up for"):
    def __init__(self, bot: commands.Bot) -> None:
        super().__init__()
        self.bot = bot
        self.repo = EventRepository(bot.db)
        self.service = EventService(bot, self.repo)

    async def cog_load(self) -> None:
        self.bot.events = self.service
        self.bot.add_dynamic_items(EventSignupButton, EventOptionsButton)  # Buttons keep working after a restart
        self.event_loop.start()

    async def cog_unload(self) -> None:
        self.event_loop.cancel()
        self.bot.remove_dynamic_items(EventSignupButton, EventOptionsButton)

    # ---------- Events starting and ending ----------
    @tasks.loop(seconds=config.EVENT_CHECK_INTERVAL)
    async def event_loop(self) -> None:
        try:
            now = datetime.now(UTC)
            for event in await self.repo.started_unannounced(now):
                try:
                    await self.service.handle_start(event, now)
                except Exception:
                    log.exception("Handling the start of event #%s failed", event.id)
            for event in await self.repo.finished(now):
                try:
                    await self.service.finish(event)
                except Exception:
                    log.exception("Ending event #%s failed", event.id)
        except Exception:
            log.exception("Event check failed")  # Keep the loop alive (e.g. database briefly down)

    @event_loop.before_loop
    async def _before_event_loop(self) -> None:
        await self.bot.wait_until_ready()
        guild_ids = {g.id for g in self.bot.guilds if config.events_enabled_in(g.id)}
        for guild in self.bot.guilds:  # Every server with /event gets the Eventer role
            if guild.id in guild_ids:
                try:
                    await ensure_event_role(guild)
                except discord.HTTPException:
                    log.warning("Could not create the %s role in %s", config.EVENT_CREATOR_ROLE, guild.name)
        try:
            await self.service.redraw_all(guild_ids)
        except Exception:
            log.exception("Redrawing events failed")

    # ---------- /event create ----------
    @app_commands.command(name="create", description="Create an event people can sign up for, in this channel")
    @event_creator_only()
    async def create(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await send_temp(interaction, "Please use this in a normal text channel.")
            return
        perms = channel.permissions_for(interaction.guild.me)
        if not (perms.view_channel and perms.send_messages):
            await send_temp(interaction, f"I need **View Channel** and **Send Messages** in {channel.mention}.")
            return
        state = EventBuilderState(timezone=await self.repo.timezone(interaction.guild_id), channel_id=channel.id,
                                  creator_name=display_name(interaction.user))
        await interaction.response.send_message(
            view=EventBuilderView(interaction.user.id, state, self.service.publish), ephemeral=True)

    # ---------- /event config ----------
    @app_commands.command(name="config", description="Choose which roles can create events (admins only)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(add_role="Let members with this role create events",
                           remove_role="Stop members with this role from creating events")
    async def config_cmd(self, interaction: discord.Interaction, add_role: Optional[discord.Role] = None,
                         remove_role: Optional[discord.Role] = None) -> None:
        guild = interaction.guild
        if add_role is not None:
            await self.repo.add_event_role(guild.id, add_role.id)
            log.info("Event role %s added in %s by %s", add_role, guild, interaction.user)
        if remove_role is not None:
            await self.repo.remove_event_role(guild.id, remove_role.id)
            log.info("Event role %s removed in %s by %s", remove_role, guild, interaction.user)
        try:
            eventer = await ensure_event_role(guild)
            always = f"<@&{eventer.id}>"
        except discord.HTTPException:
            always = f"`{config.EVENT_CREATOR_ROLE}` (I couldn't create it: I need **Manage Roles**)"
        extra = [f"<@&{rid}>" for rid in await self.repo.event_roles(guild.id)]
        await interaction.response.send_message(
            "**Who can create events**\n"
            f"Always: {always} and admins\n"
            f"Also: {', '.join(extra) if extra else '*no other roles*'}\n"
            "-# Add or remove roles with the `add_role` / `remove_role` options.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Events(bot))  # Which servers get /event is decided by servers.toml
