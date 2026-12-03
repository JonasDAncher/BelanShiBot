"""Everything that happens to a /key group: posting, clicks, Flex mode, locking, cancelling, expiring."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import discord

from config import GROUP_FULL_REMINDER_DELAY, KEY_GROUP_LIFETIME, LOCK_MESSAGE_LIFETIME
from models import ClickResult, KeyGroup, Role
from utils import display_name, send_temp
from views.key_signup import FlexOffView, build_key_content, build_key_layout, build_lock_message, key_title

log = logging.getLogger(__name__)

UTC = timezone.utc
# An interaction token can edit/delete its own private message for 15 minutes; stay a little under that
FLEX_MESSAGE_REACH = timedelta(minutes=14)


class KeyService:
    def __init__(self, bot: discord.Client, store) -> None:
        self.bot = bot
        self.store = store  # keygroups.store.DbKeyStore or MemoryKeyStore
        self._locks: dict[int, asyncio.Lock] = {}
        # (group id, user id) -> (interaction that sent the private "Flex mode on" message, when)
        self._flex_messages: dict[tuple[int, int], tuple[discord.Interaction, datetime]] = {}

    def _lock(self, group_id: int) -> asyncio.Lock:
        """One lock per group: every change to a group is processed strictly one at a time."""
        return self._locks.setdefault(group_id, asyncio.Lock())

    def _forget(self, group_id: int) -> None:
        self._locks.pop(group_id, None)
        for key in [k for k in self._flex_messages if k[0] == group_id]:
            del self._flex_messages[key]

    def _log(self, group: KeyGroup, user: discord.abc.User, text: str) -> None:
        log.info("KEY #%s (%s): %s %s", group.id, group.message_id, display_name(user), text)

    async def _load(self, interaction: discord.Interaction, group_id: int) -> KeyGroup | None:
        """The group behind a clicked button, or None (after telling the user) if it's gone."""
        group = await self.store.get(group_id)
        if group is None or group.message_id != interaction.message.id:
            # Cancelled, expired, or lost in a restart without the database: remove the dead buttons.
            # (Not on a message in the newer format: there the buttons can't go without a full redraw.)
            if not getattr(getattr(interaction.message, "flags", None), "components_v2", False):
                try:
                    await interaction.response.edit_message(view=None)
                except discord.HTTPException:
                    pass
            await send_temp(interaction, "This group is no longer active.")
            return None
        return group

    # ---------- Posting ----------
    async def post(self, interaction: discord.Interaction, group: KeyGroup, roles: dict[str, discord.Role]) -> None:
        await self.store.create(group)
        async with self._lock(group.id):  # A click right after posting waits until the message id is saved
            try:
                group.ping_text = build_key_content(group, roles)  # Part of the message body in this format
                await interaction.response.send_message(view=build_key_layout(group))
                message = await interaction.original_response()
            except discord.HTTPException:
                await self.store.delete(group.id)
                self._forget(group.id)
                raise
            group.message_id = message.id
            await self.store.save(group)

    # ---------- Role buttons ----------
    async def role_click(self, interaction: discord.Interaction, group_id: int, role: Role) -> None:
        async with self._lock(group_id):
            group = await self._load(interaction, group_id)
            if group is None:
                return
            outcome = group.click(interaction.user.id, display_name(interaction.user), role, datetime.now(UTC))
            if outcome.result is ClickResult.LOCKED:
                await send_temp(interaction, "This run is locked.")
                return
            if outcome.result is ClickResult.RESERVED:
                await send_temp(interaction, f"The {role.value} spot is reserved.")
                return
            if outcome.result is ClickResult.FULL:
                await send_temp(interaction, role.full_message)
                return
            await self.store.save(group)
            await interaction.response.edit_message(view=build_key_layout(group))

        text = {
            ClickResult.JOINED: f"joined as {role.name}",
            ClickResult.SWAPPED: f"signed up as {role.name} only",
            ClickResult.LEFT: f"left (was {role.name})",
            ClickResult.FLEX_ADDED: f"added {role.name} as Flex",
            ClickResult.FLEX_REMOVED: f"removed Flex {role.name}",
        }[outcome.result]
        if outcome.bumped is not None:
            text += f", taking the Flex spot of {outcome.bumped}"
        self._log(group, interaction.user, text)
        if outcome.result in (ClickResult.JOINED, ClickResult.SWAPPED, ClickResult.FLEX_ADDED):
            await self._remind_creator(interaction, group)

    async def _remind_creator(self, interaction: discord.Interaction, group: KeyGroup) -> None:
        """DM the creator when their (older) group fills up with five different people."""
        if not group.is_group_full() or interaction.user.id == group.creator_id:
            return
        age = (discord.utils.utcnow() - interaction.message.created_at).total_seconds()
        if age <= GROUP_FULL_REMINDER_DELAY:
            return
        text = (
            f"The key group you made in {interaction.guild.name} has been filled!\n"
            f"# [Click here to see it!]({interaction.message.jump_url})\n"
            f"-# This reminder is sent to you because you made the group more than "
            f"{GROUP_FULL_REMINDER_DELAY // 60} minutes ago."
        )
        try:
            creator = self.bot.get_user(group.creator_id) or await self.bot.fetch_user(group.creator_id)
            await creator.send(text)
        except discord.HTTPException:
            log.warning("Could not DM %s that their key group is full", group.creator_id)
        else:
            log.info("A reminder was sent to %s that their key group is full", group.creator_id)

    # ---------- Flex mode ----------
    async def flex_click(self, interaction: discord.Interaction, group_id: int) -> None:
        user = interaction.user
        async with self._lock(group_id):
            group = await self._load(interaction, group_id)
            if group is None:
                return
            if group.locked:
                await send_temp(interaction, "This run is locked.")
                return
            on = group.toggle_flex(user.id)
            await self.store.save(group)
        self._log(group, user, f"turned Flex mode {'on' if on else 'off'}")

        if on:
            await interaction.response.send_message(
                f"♾️ **Flex mode is on** for {key_title(group)}\n"
                "-# Press **Disable flex** (or ♾️ FLEX again) to stop.",
                view=FlexOffView(group_id), ephemeral=True,
            )
            self._flex_messages[(group_id, user.id)] = (interaction, datetime.now(UTC))
        else:
            await self._remove_flex_message(group_id, user.id)
            await send_temp(interaction, "Flex mode off. Your roles stay as they are; a role button now signs "
                                         "you up for just that role.")

    async def flex_off_from_message(self, interaction: discord.Interaction, group_id: int) -> None:
        """"Disable flex" on the private message: switch it off and remove that message."""
        async with self._lock(group_id):
            group = await self.store.get(group_id)
            if group is not None and interaction.user.id in group.flex_users:
                group.toggle_flex(interaction.user.id)
                await self.store.save(group)
                self._log(group, interaction.user, "turned Flex mode off")
        self._flex_messages.pop((group_id, interaction.user.id), None)
        try:
            await interaction.response.defer()
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass

    async def _remove_flex_message(self, group_id: int, user_id: int) -> None:
        """Remove the private "Flex mode on" message, if Discord still lets us reach it."""
        stored = self._flex_messages.pop((group_id, user_id), None)
        if stored is None:
            return
        flex_interaction, sent_at = stored
        if datetime.now(UTC) - sent_at > FLEX_MESSAGE_REACH:
            return  # Token expired; the user can dismiss it, and its button says Flex is already off
        try:
            await flex_interaction.delete_original_response()
        except discord.HTTPException:
            pass

    # ---------- Creator buttons ----------
    async def _require_creator(self, interaction: discord.Interaction, group: KeyGroup, verb: str) -> bool:
        if interaction.user.id == group.creator_id:
            return True
        await send_temp(interaction, f"You cannot {verb} a run you did not start!")
        return False

    async def _delete_lock_message(self, group: KeyGroup) -> None:
        message_id, group.lock_message_id, group.lock_message_at = group.lock_message_id, None, None
        if message_id is None:
            return
        try:
            channel = self.bot.get_channel(group.channel_id) or await self.bot.fetch_channel(group.channel_id)
            await channel.get_partial_message(message_id).delete()
        except discord.HTTPException:
            pass

    async def cancel(self, interaction: discord.Interaction, group_id: int) -> None:
        async with self._lock(group_id):
            group = await self._load(interaction, group_id)
            if group is None or not await self._require_creator(interaction, group, "cancel"):
                return
            await send_temp(interaction, "Run cancelled!")
            await self._delete_lock_message(group)
            try:
                await interaction.message.delete()
            except discord.HTTPException:
                pass
            await self.store.delete(group_id)
            for user_id in group.flex_users:
                await self._remove_flex_message(group_id, user_id)
        self._forget(group_id)
        self._log(group, interaction.user, "cancelled the key.")

    async def lock_toggle(self, interaction: discord.Interaction, group_id: int) -> None:
        async with self._lock(group_id):
            group = await self._load(interaction, group_id)
            if group is None or not await self._require_creator(
                    interaction, group, "un-lock" if group.locked else "lock"):
                return
            if not group.locked:
                group.locked = True
                await self.store.save(group)
                await interaction.response.edit_message(view=build_key_layout(group))
                sent = await interaction.followup.send(build_lock_message(group), wait=True)
                group.lock_message_id, group.lock_message_at = sent.id, datetime.now(UTC)
                await self.store.save(group)
                self._log(group, interaction.user, "locked the key.")
            else:
                group.locked = False
                await self._delete_lock_message(group)
                await self.store.save(group)
                await interaction.response.edit_message(view=build_key_layout(group))
                await send_temp(interaction, "Run un-locked!\nRole buttons activated.")
                self._log(group, interaction.user, "un-locked the key.")

    # ---------- Housekeeping ----------
    async def housekeeping(self, now: datetime | None = None) -> None:
        """Delete old "Run locked!" messages, and silently retire groups older than KEY_GROUP_LIFETIME."""
        now = now or datetime.now(UTC)
        for stale in await self.store.lock_messages_before(now - timedelta(seconds=LOCK_MESSAGE_LIFETIME)):
            async with self._lock(stale.id):
                group = await self.store.get(stale.id)
                if group is not None and group.lock_message_id is not None:
                    await self._delete_lock_message(group)
                    await self.store.save(group)

        for old in await self.store.created_before(now - timedelta(seconds=KEY_GROUP_LIFETIME)):
            await self._retire(old.id)
            log.info("KEY #%s retired after %s hours", old.id, KEY_GROUP_LIFETIME // 3600)

    async def retire_old_format(self) -> None:
        """Groups posted as embeds before the switch to the newer format can't be redrawn: retire them."""
        for old in await self.store.old_format_groups():
            await self._retire(old.id)
            log.info("KEY #%s retired: posted in the old message format", old.id)

    async def _retire(self, group_id: int) -> None:
        """Remove all buttons (no ping, no message, text untouched) and stop tracking the group."""
        async with self._lock(group_id):
            group = await self.store.get(group_id)
            if group is None:
                return
            if group.message_id is not None:
                try:
                    channel = self.bot.get_channel(group.channel_id) or await self.bot.fetch_channel(group.channel_id)
                    # The newer format needs a redraw without the buttons; an old embed just drops them
                    retired = {"view": build_key_layout(group, buttons=False)} if group.layout_v2 else {"view": None}
                    await channel.get_partial_message(group.message_id).edit(**retired)
                except discord.HTTPException:
                    pass
            await self._delete_lock_message(group)
            await self.store.delete(group.id)
        self._forget(group_id)
