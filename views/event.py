"""The /event sign-up message (same box as a raid), its persistent buttons and the organiser's options menu."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import discord
from discord import ui

from events.entities import Attendance, Event, EventSignup, EventStatus, SignupStatus
from events.permissions import can_manage
from utils import send_temp
from views.raid import ConfirmView, column, divider, schedule_text

log = logging.getLogger(__name__)

ATTENDANCE_EMOJI = {Attendance.ATTENDING: "✅", Attendance.TENTATIVE: "❔"}


# ---------- The sign-up message ----------
def event_box(*, title: str, body: str, signups: list[EventSignup], footer: str,
              colour: discord.Colour) -> ui.Container:
    """Title | date, time and description | Attending, Tentative | footer. Also used by the builder's preview."""
    attending = [s for s in signups if s.attendance is Attendance.ATTENDING]
    tentative = [s for s in signups if s.attendance is Attendance.TENTATIVE]
    return ui.Container(
        ui.TextDisplay(f"# **{title}**"),
        divider(),
        ui.TextDisplay(body),
        divider(),
        ui.TextDisplay(f"**✅ Attending ({len(attending)})**\n{column(attending)}"),
        ui.TextDisplay(f"**❔ Tentative ({len(tentative)})**\n{column(tentative)}"),
        divider(),
        ui.TextDisplay(f"-# {footer}"),
        accent_colour=colour,
    )


def is_in_progress(event: Event) -> bool:
    return event.start_at <= datetime.now(timezone.utc) < event.end_at


def build_event_layout(event: Event, signups: list[EventSignup]) -> ui.LayoutView:
    """The posted event, in whichever state it's in. Only an active event has buttons."""
    attending = sum(s.attendance is Attendance.ATTENDING for s in signups)
    footer = f"Event #{event.id} • Hosted by {discord.utils.escape_markdown(event.creator_name)} • {attending} attending"
    start, end = int(event.start_at.timestamp()), int(event.end_at.timestamp())
    title = event.title
    if event.status is EventStatus.CANCELLED:
        title = f"❌ CANCELLED: {event.title}"
        body = f"**This event has been cancelled.**\n-# Was planned for <t:{start}:F>"
        colour = discord.Colour.red()
    elif event.status is EventStatus.ENDED:
        body = f"🏁 **This event has ended** <t:{end}:R>.\n-# It started <t:{start}:F>\n\n{event.description}"
        colour = discord.Colour.dark_grey()
    else:
        active = is_in_progress(event)
        title = f"{'🟢 ' if active else ''}{event.title}"
        body = schedule_text(event.start_at, event.end_at, event.duration_minutes, noun="Event") + f"\n\n{event.description}"
        colour = discord.Colour.green() if active else discord.Colour.blurple()
    view = ui.LayoutView(timeout=None)
    view.add_item(event_box(title=title, body=body, signups=signups, footer=footer, colour=colour))
    if event.status is EventStatus.ACTIVE:
        view.add_item(ui.ActionRow(EventSignupButton(event.id, Attendance.ATTENDING),
                                   EventSignupButton(event.id, Attendance.TENTATIVE),
                                   EventOptionsButton(event.id)))
    return view


# ---------- Persistent buttons ----------
class EventSignupButton(ui.DynamicItem[ui.Button], template=r"event:(?P<event>[0-9]+):(?P<choice>attending|tentative)"):
    """custom_id carries the event id, so the buttons keep working across restarts."""

    def __init__(self, event_id: int, attendance: Attendance) -> None:
        super().__init__(ui.Button(label=attendance.value, emoji=ATTENDANCE_EMOJI[attendance],
                                   custom_id=f"event:{event_id}:{attendance.name.lower()}"))
        self.event_id, self.attendance = event_id, attendance

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match: re.Match, /):
        return cls(int(match["event"]), Attendance[match["choice"].upper()])

    async def callback(self, interaction: discord.Interaction) -> None:
        result = await interaction.client.events.toggle(self.event_id, interaction.message.id, interaction.user,
                                                        self.attendance)
        if result.status is SignupStatus.OVER:
            await send_temp(interaction, "This event is over, so sign-ups are closed.")
        elif result.status in (SignupStatus.STALE, SignupStatus.MISSING):
            await send_temp(interaction, "This sign-up is outdated, so I'm removing it.")
            try:
                await interaction.message.delete()
            except discord.HTTPException:
                pass
        else:
            await interaction.response.edit_message(view=build_event_layout(result.event, result.signups))


class EventOptionsButton(ui.DynamicItem[ui.Button], template=r"event:(?P<event>[0-9]+):options"):
    """Opens the organiser's menu. Everyone sees it; only the creator and admins can use it."""

    def __init__(self, event_id: int) -> None:
        super().__init__(ui.Button(label="Options", emoji="⚙️", style=discord.ButtonStyle.secondary,
                                   custom_id=f"event:{event_id}:options"))
        self.event_id = event_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match: re.Match, /):
        return cls(int(match["event"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        event = await interaction.client.events.repo.get(self.event_id, interaction.guild_id)
        if event is None or event.message_id != interaction.message.id:
            await send_temp(interaction, "This sign-up is outdated.")
            return
        if not isinstance(interaction.user, discord.Member) or not can_manage(interaction.user, event):
            await send_temp(interaction, "Only the event's creator and admins can manage this event.")
            return
        await interaction.response.send_message(options_text(event), view=EventOptionsView(event, interaction.user.id),
                                                ephemeral=True)


# ---------- Organiser's options menu ----------
def options_text(event: Event) -> str:
    return (f"**{discord.utils.escape_markdown(event.title)}** (event #{event.id}), "
            f"<t:{int(event.start_at.timestamp())}:F>\nWhat do you want to do?")


class EventOptionsView(ui.View):
    """Private menu for the creator and admins. Cancel and Delete ask for confirmation first."""

    def __init__(self, event: Event, user_id: int) -> None:
        super().__init__(timeout=180)
        self.event, self.user_id = event, user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    async def _confirm(self, interaction: discord.Interaction, question: str, label: str, action) -> None:
        async def on_confirm(inter: discord.Interaction) -> None:
            await inter.response.edit_message(content="Working on it…", view=None)
            event = await inter.client.events.repo.get(self.event.id, inter.guild_id)  # Re-read: it may have changed
            if event is None:
                result = "That event no longer exists."
            elif event.status is not EventStatus.ACTIVE and label != "Delete":
                result = "That event is already over."
            else:
                result = await action(inter, event)
            await inter.edit_original_response(content=result)

        async def on_back(inter: discord.Interaction) -> None:
            await inter.response.edit_message(content=options_text(self.event), view=EventOptionsView(self.event, self.user_id))

        self.stop()
        await interaction.response.edit_message(
            content=question, view=ConfirmView(self.user_id, on_confirm, label=label, on_cancel=on_back, cancel_label="Back"))

    @ui.button(label="Edit event", emoji="✏️", style=discord.ButtonStyle.primary)
    async def edit_event(self, interaction: discord.Interaction, button: ui.Button) -> None:
        from views.event_builder import EventBuilderState, EventBuilderView
        service = interaction.client.events
        event = await service.repo.get(self.event.id, interaction.guild_id)  # Latest values
        if event is None or event.status is not EventStatus.ACTIVE:
            await interaction.response.edit_message(content="That event is no longer active.", view=None)
            return
        self.stop()
        signups = await service.repo.signups(event.id)
        # This menu is an older-format message and can't become the editor, so the editor opens below it
        await interaction.response.edit_message(content=f"✏️ The editor for event #{event.id} opened below.", view=None)
        await interaction.followup.send(
            view=EventBuilderView(self.user_id, EventBuilderState.from_event(event), service.save_edit, signups),
            ephemeral=True)

    @ui.button(label="Cancel event", emoji="❌", style=discord.ButtonStyle.secondary)
    async def cancel_event(self, interaction: discord.Interaction, button: ui.Button) -> None:
        await self._confirm(
            interaction,
            f"Cancel **{discord.utils.escape_markdown(self.event.title)}**?\n"
            "-# The post is marked as cancelled, and everyone signed up is pinged.",
            "Cancel event", self._do_cancel)

    @ui.button(label="Delete event", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def delete_event(self, interaction: discord.Interaction, button: ui.Button) -> None:
        await self._confirm(
            interaction,
            f"Delete **{discord.utils.escape_markdown(self.event.title)}** and its sign-ups?\n"
            "-# The post is removed and nobody is notified.",
            "Delete", self._do_delete)

    @staticmethod
    async def _do_cancel(interaction: discord.Interaction, event: Event) -> str:
        await interaction.client.events.cancel(event, interaction.user.display_name)
        return f"❌ Event #{event.id} cancelled."

    @staticmethod
    async def _do_delete(interaction: discord.Interaction, event: Event) -> str:
        await interaction.client.events.delete(event)
        return f"🗑️ Event #{event.id} deleted."
