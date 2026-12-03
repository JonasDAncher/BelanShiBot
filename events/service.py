"""Glue between the event repository and Discord: posting, redrawing, sign-ups, start ping, end, cancel, edits."""
from __future__ import annotations

import logging
from datetime import datetime

import discord

import config
from events.entities import UTC, Attendance, Event, EventDraft, EventStatus, SignupResult, SignupStatus
from events.repository import EventRepository
from utils import display_name
from views.event import build_event_layout

log = logging.getLogger(__name__)


class EventService:
    def __init__(self, bot: discord.Client, repo: EventRepository) -> None:
        self.bot = bot
        self.repo = repo

    async def _channel(self, event: Event):
        return self.bot.get_channel(event.channel_id) or await self.bot.fetch_channel(event.channel_id)

    # ---------- The message ----------
    async def post(self, event: Event) -> discord.Message:
        channel = await self._channel(event)
        message = await channel.send(view=build_event_layout(event, await self.repo.signups(event.id)))
        await self.repo.set_message_id(event.id, message.id)
        event.message_id = message.id
        return message

    async def refresh(self, event: Event) -> None:
        """Redraw the message in place; post it again if it was deleted (only while the event is active)."""
        if event.message_id is not None:
            channel = await self._channel(event)
            try:
                await channel.get_partial_message(event.message_id).edit(
                    view=build_event_layout(event, await self.repo.signups(event.id)))
                return
            except discord.NotFound:
                pass
        if event.status is EventStatus.ACTIVE:
            await self.post(event)

    async def refresh_names(self, event: Event) -> None:
        """Show server nicknames, also ones set or changed after signing up."""
        guild = self.bot.get_guild(event.guild_id)
        if guild is None:
            return
        changed: dict[int, str] = {}
        for signup in await self.repo.signups(event.id):
            member = guild.get_member(signup.user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(signup.user_id)
                except discord.HTTPException:
                    continue  # Left the server, or not reachable: keep the saved name
            if display_name(member) != signup.display_name:
                changed[signup.user_id] = display_name(member)
        if changed:
            await self.repo.rename_signups(event.id, changed)

    async def redraw_all(self, guild_ids: set[int]) -> None:
        """At startup: active events get the look and buttons of the code that is running now."""
        for event in await self.repo.active():
            if event.guild_id not in guild_ids:
                continue
            try:
                await self.refresh_names(event)
                await self.refresh(event)
            except discord.HTTPException as e:
                log.warning("Could not redraw event #%s: %s", event.id, e)

    # ---------- Sign-ups ----------
    async def toggle(self, event_id: int, message_id: int, user: discord.abc.User,
                     attendance: Attendance) -> SignupResult:
        result = await self.repo.toggle(event_id, message_id, user.id, display_name(user), attendance)
        if result.status in (SignupStatus.JOINED, SignupStatus.SWAPPED, SignupStatus.LEFT):
            log.info("EVENT #%s - %s: %s %s", event_id, display_name(user), result.status.name, attendance.name)
        return result

    # ---------- Start and end ----------
    async def handle_start(self, event: Event, now: datetime) -> None:
        """Show it as in progress and ping everyone attending (once; not if noticed too late)."""
        if not await self.repo.claim_start(event.id):
            return
        try:
            await self.refresh_names(event)
            await self.refresh(event)
        except discord.HTTPException:
            log.exception("Could not mark event #%s as in progress", event.id)
        if (now - event.start_at).total_seconds() > config.EVENT_START_GRACE:
            log.info("Event #%s started a while ago; no start ping sent", event.id)
            return
        attending = [s.user_id for s in await self.repo.signups(event.id) if s.attendance is Attendance.ATTENDING]
        if not attending:
            return
        link = ""
        if event.message_id:
            link = f"\n-# Event: https://discord.com/channels/{event.guild_id}/{event.channel_id}/{event.message_id}"
        channel = await self._channel(event)
        await channel.send(
            f"**{discord.utils.escape_markdown(event.title)}** is starting now! 🎉\n"
            + " ".join(f"<@{uid}>" for uid in attending) + link,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False,
                                                     users=[discord.Object(uid) for uid in attending]),
        )
        log.info("Sent start ping for event #%s to %s attendee(s)", event.id, len(attending))

    async def finish(self, event: Event) -> None:
        """The event is over: mark it ended (buttons removed, lists kept)."""
        if await self.repo.set_status(event.id, EventStatus.ENDED):
            event.status = EventStatus.ENDED
            try:
                await self.refresh(event)
            except discord.HTTPException as e:
                log.warning("Could not mark event #%s as ended: %s", event.id, e)
            log.info("Event #%s ended", event.id)

    # ---------- Organiser actions ----------
    async def cancel(self, event: Event, cancelled_by: str) -> None:
        """Marked as cancelled (buttons removed); everyone signed up is pinged."""
        if not await self.repo.set_status(event.id, EventStatus.CANCELLED):
            return
        event.status = EventStatus.CANCELLED
        log.info("Event #%s cancelled by %s", event.id, cancelled_by)
        try:
            await self.refresh(event)
        except discord.HTTPException as e:
            log.warning("Could not mark event #%s as cancelled: %s", event.id, e)
        user_ids = [s.user_id for s in await self.repo.signups(event.id)]
        if not user_ids:
            return
        try:
            channel = await self._channel(event)
            await channel.send(
                f"❌ **{discord.utils.escape_markdown(event.title)}** on <t:{int(event.start_at.timestamp())}:F> has "
                f"been cancelled by {discord.utils.escape_markdown(cancelled_by)}.\n" + " ".join(f"<@{u}>" for u in user_ids),
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False,
                                                         users=[discord.Object(u) for u in user_ids]))
        except discord.HTTPException:
            log.exception("Could not post the cancellation notice for event #%s", event.id)

    async def delete(self, event: Event) -> None:
        if event.message_id is not None:
            try:
                channel = await self._channel(event)
                await channel.get_partial_message(event.message_id).delete()
            except discord.HTTPException:
                pass
        await self.repo.delete(event.id)
        log.info("Event #%s deleted", event.id)

    # ---------- Builder handlers ----------
    async def publish(self, interaction: discord.Interaction, state) -> tuple[bool, str]:
        """Publish button: save the event and post it in the channel /event create was used in."""
        draft = EventDraft(state.title, state.description, state.start_at, state.end_at)
        event_id = await self.repo.create(guild_id=interaction.guild_id, channel_id=state.channel_id,
                                          timezone=state.timezone, draft=draft, user_id=interaction.user.id,
                                          creator_name=state.creator_name)
        event = await self.repo.get(event_id)
        try:
            message = await self.post(event)
        except discord.HTTPException:
            log.exception("Could not post event #%s in channel %s", event_id, state.channel_id)
            await self.repo.delete(event_id)
            return False, "I couldn't post in this channel. Check my permissions here"
        log.info("Event #%s created in guild %s by %s", event_id, interaction.guild_id, interaction.user)
        return True, f"✅ Published: {message.jump_url}"

    async def save_edit(self, interaction: discord.Interaction, state) -> tuple[bool, str]:
        """Save changes from the editor. Sign-ups are kept."""
        event = await self.repo.get(state.event_id, interaction.guild_id)
        if event is None or event.status is not EventStatus.ACTIVE:
            return True, "That event is no longer active, so nothing was saved."
        now = datetime.now(UTC)
        if state.end_at <= now:
            return False, "That event would already be over. Change the date or time"
        draft = EventDraft(state.title, state.description, state.start_at, state.end_at)
        await self.repo.update(event.id, draft, restart=state.start_at > now and state.start_at != event.start_at)
        updated = await self.repo.get(event.id)
        try:
            await self.refresh(updated)
        except discord.HTTPException:
            log.exception("Could not update the message of event #%s", event.id)
        log.info("Event #%s edited by %s", event.id, interaction.user)
        link = f" https://discord.com/channels/{updated.guild_id}/{updated.channel_id}/{updated.message_id}"
        return True, f"✅ Event #{event.id} updated.{link if updated.message_id else ''}"
