"""The /event command group, and the background task that handles events starting and ending."""
import logging
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
from events.entities import UTC
from events.permissions import event_creator_only
from events.repository import EventRepository
from events.service import EventService
from utils import display_name, send_temp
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

    # ---------- /event config role | clear (admins only) ----------
    config_group = app_commands.Group(name="config", description="Choose who can create events (admins only)")

    async def _reply_setting(self, interaction: discord.Interaction, done: str) -> None:
        role_id = await self.repo.creator_role(interaction.guild_id)
        who = f"<@&{role_id}> and admins" if role_id else "only admins"
        await interaction.response.send_message(
            f"{done}\n**Who can create events:** {who}", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    @config_group.command(name="role", description="Set the role whose members can create events (admins always can)")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(role="Members with this role can create events; replaces an earlier choice")
    async def config_role(self, interaction: discord.Interaction, role: discord.Role) -> None:
        await self.repo.set_creator_role(interaction.guild_id, role.id)
        log.info("Event role set to %s in %s by %s", role, interaction.guild, interaction.user)
        await self._reply_setting(interaction, f"✅ Event role set to {role.mention}.")

    @config_group.command(name="clear", description="Remove the event role, so only admins can create events")
    @app_commands.checks.has_permissions(administrator=True)
    async def config_clear(self, interaction: discord.Interaction) -> None:
        await self.repo.set_creator_role(interaction.guild_id, None)
        log.info("Event role cleared in %s by %s", interaction.guild, interaction.user)
        await self._reply_setting(interaction, "✅ Event role removed.")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Events(bot))  # Which servers get /event is decided by servers.toml
