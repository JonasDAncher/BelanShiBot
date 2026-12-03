"""Glue between the repository and Discord: posting, refreshing, reposting, signing up, the RaidParticipant role."""
from __future__ import annotations

import logging
from datetime import datetime

import discord

import config
from models import Role
from raids.entities import RaidDraft, RaidEvent, ToggleResult, ToggleStatus
from raids.repository import RaidRepository
from raids.schedule import UTC, occurrence_at
from utils import display_name, ensure_raid_role
from views.raid import build_cancelled_layout, build_raid_layout

log = logging.getLogger(__name__)


class RaidService:
    def __init__(self, bot: discord.Client, repo: RaidRepository) -> None:
        self.bot = bot
        self.repo = repo

    async def _channel(self, event: RaidEvent):
        return self.bot.get_channel(event.channel_id) or await self.bot.fetch_channel(event.channel_id)

    async def post(self, event: RaidEvent) -> discord.Message:
        """Post the sign-up message for the event's current occurrence."""
        channel = await self._channel(event)
        signups = await self.repo.get_signups(event.id, event.cycle)
        message = await channel.send(view=build_raid_layout(event, signups))
        await self.repo.set_message_id(event.id, message.id)
        event.message_id, event.layout_v2 = message.id, True
        return message

    async def refresh(self, event: RaidEvent) -> None:
        """Redraw the existing message (text and buttons) in place; post a new one if it has been deleted.

        A sign-up still in the old embed format can't be turned into the newer format, so it's replaced by a
        fresh one. The same happens if Discord refuses the edit for another reason of that kind.
        """
        if event.message_id is not None and not event.layout_v2:
            log.info("Raid #%s: moving its sign-up to the newer message format", event.id)
            await self.repost(event)
            return
        if event.message_id is not None:
            channel = await self._channel(event)
            signups = await self.repo.get_signups(event.id, event.cycle)
            try:
                await channel.get_partial_message(event.message_id).edit(view=build_raid_layout(event, signups))
                return
            except discord.NotFound:
                pass
            except discord.HTTPException as e:
                if e.status != 400:
                    raise
                log.warning("Raid #%s: couldn't edit its sign-up (%s); posting a fresh one", event.id, e)
                await self.repost(event)
                return
        await self.post(event)

    async def refresh_names(self, event: RaidEvent) -> None:
        """Update the names shown on the sign-up: server nickname first, the Discord name only as a fallback.

        Names are saved when people sign up; this catches nicknames set or changed afterwards.
        """
        guild = self.bot.get_guild(event.guild_id)
        if guild is None:
            return
        changed: dict[int, str] = {}
        for signup in await self.repo.get_signups(event.id, event.cycle):
            member = guild.get_member(signup.user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(signup.user_id)
                except discord.NotFound:
                    continue  # Left the server: keep the saved name
                except discord.HTTPException:
                    log.warning("Could not look up member %s for raid #%s", signup.user_id, event.id)
                    continue
            name = display_name(member)
            if name != signup.display_name:
                changed[signup.user_id] = name
        if changed:
            await self.repo.rename_signups(event.id, event.cycle, changed)
            log.info("Raid #%s: updated %s sign-up name(s)", event.id, len(changed))

    async def redraw_all(self, guild_ids: set[int] | None = None) -> None:
        """Redraw every active raid's sign-up with the current code, so a new look reaches existing raids."""
        events = await self.repo.all_active_events()
        redrawn = 0
        for event in events:
            if guild_ids is not None and event.guild_id not in guild_ids:
                continue
            try:
                await self.refresh_names(event)
                await self.refresh(event)
                redrawn += 1
            except discord.HTTPException as e:
                log.warning("Could not redraw the sign-up of raid #%s: %s", event.id, e)
        log.info("Redrew %s raid sign-up(s)", redrawn)

    async def repost(self, event: RaidEvent) -> None:
        """Post a fresh message (bumping it to the bottom of the channel) and remove the old one."""
        old_message_id = event.message_id
        try:
            await self.post(event)
        except discord.NotFound:
            log.warning("Channel for raid #%s no longer exists; deactivating it", event.id)
            signups = await self.repo.get_signups(event.id, event.cycle)
            await self.repo.deactivate(event.id)
            await self.release_participants(event.guild_id, [s.user_id for s in signups])
            return
        except discord.Forbidden:
            log.warning("Missing permission to post raid #%s in channel %s", event.id, event.channel_id)
            return
        await self.delete_message(event.channel_id, old_message_id)

    async def delete_message(self, channel_id: int, message_id: int | None) -> None:
        if message_id is None:
            return
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            await channel.get_partial_message(message_id).delete()
        except discord.HTTPException:
            pass  # Already gone / no access: nothing to clean up

    async def delete_event(self, event: RaidEvent) -> None:
        signups = await self.repo.get_signups(event.id, event.cycle)
        await self.delete_message(event.channel_id, event.message_id)
        await self.repo.delete_event(event.id, event.guild_id)
        await self.release_participants(event.guild_id, [s.user_id for s in signups])

    # ---------- Editing ----------
    async def save_edit(self, interaction: discord.Interaction, state) -> tuple[bool, str]:
        """Save changes made in the raid editor (views.raid_builder). Sign-ups are kept."""
        event = await self.repo.get_event(state.event_id, interaction.guild_id)  # Re-read: it may have changed
        if event is None:
            return True, "That raid no longer exists, so nothing was saved."
        now = datetime.now(UTC)
        if state.date_touched or state.schedule_changed:
            start, end = state.planned(now)
        else:  # Only text/requirements changed: keep the current date, even if it moved on meanwhile
            start, end = event.occurrence_start, event.occurrence_end
        if end <= now:
            return False, "That raid would already be over. Change the date or time"
        draft = RaidDraft(state.title, state.description or "", state.min_item_level, state.enchants_required,
                          state.consumables_required, state.start_minute, state.duration_minutes, state.weekdays)
        await self.repo.update_event(event.id, event.guild_id, draft, start, end, interaction.user.id,
                                     rearm_start=start > now and start != event.occurrence_start)
        updated = await self.repo.get_event(event.id)
        try:
            await self.refresh(updated)
        except discord.HTTPException:
            log.exception("Could not update the sign-up message of raid #%s", event.id)
        log.info("Raid #%s edited by %s", event.id, interaction.user)
        link = ""
        if updated.message_id:
            link = f" https://discord.com/channels/{updated.guild_id}/{updated.channel_id}/{updated.message_id}"
        return True, f"✅ Raid #{event.id} updated.{link}"

    # ---------- Officer options: skip / cancel ----------
    async def _notify_cancelled(self, event: RaidEvent, user_ids: list[int], cancelled_by: str, extra: str) -> None:
        """Tell the channel (and ping everyone who was signed up) that an occurrence won't happen."""
        start = int(event.occurrence_start.timestamp())
        text = (f"❌ **{discord.utils.escape_markdown(event.title)}** on <t:{start}:F> has been cancelled "
                f"by {discord.utils.escape_markdown(cancelled_by)}. {extra}")
        if user_ids:
            text += "\n" + " ".join(f"<@{uid}>" for uid in user_ids)
        channel = await self._channel(event)
        await channel.send(text, allowed_mentions=discord.AllowedMentions(
            everyone=False, roles=False, users=[discord.Object(uid) for uid in user_ids]))

    async def skip_occurrence(self, event: RaidEvent, cancelled_by: str) -> RaidEvent | None:
        """Cancel the current occurrence and move straight on to the next scheduled one.

        Returns the updated event, or None if the occurrence had already moved on (someone else got there first).
        """
        signups = await self.repo.get_signups(event.id, event.cycle)
        # The first occurrence ending after the current one ends is the next one
        start, end = occurrence_at(event.start_minute, event.duration_minutes, event.weekdays,
                                   event.timezone, max(event.occurrence_end, datetime.now(UTC)))
        rolled = await self.repo.roll_over(event.id, event.cycle, start, end)
        if rolled is None:
            return None
        updated, user_ids = rolled
        log.info("Raid #%s: occurrence %s skipped by %s", event.id, event.occurrence_start.isoformat(), cancelled_by)
        try:
            await self._notify_cancelled(event, [s.user_id for s in signups], cancelled_by,
                                         "A sign-up for the next one is below.")
        except discord.HTTPException:
            log.exception("Could not post the cancellation notice for raid #%s", event.id)
        await self.repost(updated)  # Fresh sign-up at the bottom; removes the old message
        await self.release_participants(event.guild_id, user_ids)
        return updated

    async def end_occurrence(self, event: RaidEvent, ended_by: str) -> RaidEvent | None:
        """Finish the running raid now and post the sign-up for the next date.

        Returns the updated event, or None if it had already moved on.
        """
        start, end = occurrence_at(event.start_minute, event.duration_minutes, event.weekdays,
                                   event.timezone, max(event.occurrence_end, datetime.now(UTC)))
        rolled = await self.repo.roll_over(event.id, event.cycle, start, end)
        if rolled is None:
            return None
        updated, user_ids = rolled
        log.info("Raid #%s ended early by %s", event.id, ended_by)
        await self.repost(updated)
        await self.release_participants(event.guild_id, user_ids)
        return updated

    async def cancel_event(self, event: RaidEvent, cancelled_by: str) -> None:
        """Stop the raid for good. The sign-up message stays, marked as cancelled and without buttons."""
        signups = await self.repo.get_signups(event.id, event.cycle)
        await self.repo.deactivate(event.id)
        log.info("Raid #%s cancelled by %s", event.id, cancelled_by)
        if event.message_id is not None:
            try:
                channel = await self._channel(event)
                await channel.get_partial_message(event.message_id).edit(
                    view=build_cancelled_layout(event, signups, cancelled_by))
            except discord.HTTPException:
                log.warning("Could not mark the sign-up message of raid #%s as cancelled", event.id)
        try:
            await self._notify_cancelled(event, [s.user_id for s in signups], cancelled_by,
                                         "The raid will not repeat.")
        except discord.HTTPException:
            log.exception("Could not post the cancellation notice for raid #%s", event.id)
        await self.release_participants(event.guild_id, [s.user_id for s in signups])

    async def toggle_signup(self, event_id: int, message_id: int, user: discord.abc.User, role: Role) -> ToggleResult:
        result = await self.repo.toggle_signup(
            event_id, message_id, user.id, display_name(user), role, datetime.now(UTC)
        )
        if result.status in (ToggleStatus.JOINED, ToggleStatus.LEFT, ToggleStatus.SWAPPED):
            log.info("RAID #%s - %s: %s %s", event_id, user.display_name, result.status.name, role.name)
        return result

    # ---------- RaidParticipant role ----------
    async def participant_role(self, guild: discord.Guild) -> discord.Role | None:
        """The guild's RaidParticipant role (created if missing), or None if it can't be used."""
        try:
            role = await ensure_raid_role(guild)
        except discord.HTTPException:
            log.exception("Could not create the %s role in %s", config.RAID_PARTICIPANT_ROLE, guild.name)
            return None
        if not role.is_assignable():
            log.warning("Can't assign %s in %s: it is above my top role or I lack Manage Roles",
                        role.name, guild.name)
            return None
        return role

    async def update_member_role(self, member: discord.Member, result: ToggleResult) -> None:
        """Give the role on joining a raid; take it away on leaving, unless they're still in another raid."""
        try:
            if result.status is ToggleStatus.JOINED:
                role = await self.participant_role(member.guild)
                if role is not None and role not in member.roles:
                    await member.add_roles(role, reason=f"Signed up for raid #{result.event.id}")
            elif result.status is ToggleStatus.LEFT:
                await self.release_participants(member.guild.id, [member.id])
        except discord.HTTPException:
            log.exception("Could not update the %s role of %s", config.RAID_PARTICIPANT_ROLE, member)

    async def release_participants(self, guild_id: int, user_ids: list[int]) -> None:
        """Remove the role from these users, except those still signed up for another raid in the guild."""
        guild = self.bot.get_guild(guild_id)
        if guild is None or not user_ids:
            return
        role = discord.utils.get(guild.roles, name=config.RAID_PARTICIPANT_ROLE)
        if role is None or not role.is_assignable():
            return
        keep = await self.repo.still_signed_up(guild_id, user_ids)
        for user_id in set(user_ids) - keep:
            try:
                member = guild.get_member(user_id) or await guild.fetch_member(user_id)
                if role in member.roles:
                    await member.remove_roles(role, reason="Raid finished or sign-up removed")
            except discord.NotFound:
                pass  # Left the server
            except discord.HTTPException:
                log.exception("Could not remove %s from user %s in %s", role.name, user_id, guild.name)

    # ---------- Raid start ----------
    async def handle_start(self, event: RaidEvent, now: datetime) -> None:
        """When a raid starts: show it as in progress, and ping RaidParticipant (once per occurrence).

        The ping is skipped if the bot only notices more than RAID_REMINDER_GRACE seconds late (e.g. after downtime).
        """
        if not await self.repo.claim_reminder(event.id, event.cycle):
            return  # Already handled
        try:
            await self.refresh_names(event)
            await self.refresh(event)  # build_raid_layout shows it as in progress now
        except discord.HTTPException:
            log.exception("Could not mark raid #%s as in progress", event.id)
        if (now - event.occurrence_start).total_seconds() > config.RAID_REMINDER_GRACE:
            log.info("Raid #%s started a while ago; no start reminder sent", event.id)
            return
        await self._send_start_reminder(event)

    async def _send_start_reminder(self, event: RaidEvent) -> None:
        if not await self.repo.get_signups(event.id, event.cycle):
            log.info("Raid #%s started with no sign-ups; no reminder sent", event.id)
            return  # Pinging the role would only reach people from other raids
        guild = self.bot.get_guild(event.guild_id)
        if guild is None:
            return
        role = await self.participant_role(guild)
        if role is None:
            return
        channel = await self._channel(event)
        link = ""
        if event.message_id:
            link = f"\n-# Sign-up: https://discord.com/channels/{event.guild_id}/{event.channel_id}/{event.message_id}"
        await channel.send(
            f"{role.mention} **{discord.utils.escape_markdown(event.title)}** is starting now! ⚔️{link}",
            allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=[role]),
        )
        log.info("Sent start reminder for raid #%s", event.id)
