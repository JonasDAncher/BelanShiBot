"""Step-by-step raid builder: a private draft message with one button per field and a Publish button."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import ui

from raids.schedule import (
    UTC, ScheduleError, format_days, format_duration, format_start, local_datetime, parse_date, parse_days,
    parse_duration, parse_time,
)

log = logging.getLogger(__name__)

BUILDER_TIMEOUT = 30 * 60  # Seconds of inactivity before the draft's buttons stop working
DEFAULT_DURATION = 2 * 60 + 30  # Minutes


@dataclass
class RaidBuilderState:
    """Everything the officer has filled in so far."""
    timezone: str
    channel_id: int
    title: str | None = None
    description: str | None = None
    first_date: date | None = None
    start_minute: int | None = None
    weekdays: int = 0
    duration_minutes: int = DEFAULT_DURATION
    min_item_level: int | None = None
    enchants_required: bool = False
    consumables_required: bool = False

    def checklist(self) -> list[tuple[str, bool]]:
        return [
            ("Title", bool(self.title)),
            ("Description", bool(self.description)),
            ("Date & time", self.first_date is not None and self.start_minute is not None),
            ("Repeats on", bool(self.weekdays)),
        ]

    @property
    def complete(self) -> bool:
        return all(done for _, done in self.checklist())

    @property
    def first_start(self) -> datetime | None:
        if self.first_date is None or self.start_minute is None:
            return None
        return local_datetime(self.first_date, self.start_minute, self.timezone)

    @property
    def first_end(self) -> datetime | None:
        start = self.first_start
        return None if start is None else start + timedelta(minutes=self.duration_minutes)


# Saves and posts the raid; returns the sign-up's link, or None if it couldn't be posted
PublishHandler = Callable[[discord.Interaction, RaidBuilderState], Awaitable[str | None]]


# ---------- Rendering ----------
def builder_content(state: RaidBuilderState, error: str | None = None) -> str:
    checks = " · ".join(f"{'✅' if done else '⬜'} {name}" for name, done in state.checklist())
    text = ("**New raid**: fill in each field with the buttons below, then press **Publish**.\n"
            f"Required: {checks}")
    if error:
        text += f"\n⚠️ {error}"
    return text


def builder_embed(state: RaidBuilderState) -> discord.Embed:
    embed = discord.Embed(
        title=state.title or "Title not set",
        description=state.description or "*No description yet*",
        colour=discord.Colour.blurple() if state.complete else discord.Colour.light_grey(),
    )
    start = state.first_start
    if start is not None:
        ts = int(start.timestamp())
        first = f"<t:{ts}:F> · <t:{ts}:R>"
    elif state.start_minute is not None:
        first = f"Date not set, {format_start(state.start_minute)}"
    else:
        first = "Not set"
    embed.add_field(name="🗓️ First raid", value=first, inline=False)
    embed.add_field(name="🔁 Repeats on", value=format_days(state.weekdays) if state.weekdays else "Not set")
    embed.add_field(name="⏱️ Duration", value=format_duration(state.duration_minutes))
    embed.add_field(name="📢 Channel", value=f"<#{state.channel_id}>")
    ilvl = f"**{state.min_item_level}+**" if state.min_item_level else "No minimum"
    embed.add_field(
        name="📋 Requirements",
        value=(f"Item level: {ilvl}\n"
               f"Enchants: {'✅ Required' if state.enchants_required else '➖ Not required'}\n"
               f"Consumables: {'✅ Required' if state.consumables_required else '➖ Not required'}"),
        inline=False,
    )
    embed.set_footer(text=f"Preview, only you can see this • Times are {state.timezone} time")
    return embed


# ---------- Modal for one field ----------
class FieldModal(ui.Modal):
    """A modal with one or more text inputs. `apply` stores the values, or raises ScheduleError."""

    def __init__(self, builder: "RaidBuilderView", title: str, inputs: list[ui.TextInput],
                 apply: Callable[[list[str]], None]) -> None:
        super().__init__(title=title)
        self.builder, self.inputs, self.apply = builder, inputs, apply
        for item in inputs:
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        error = None
        try:
            self.apply([item.value.strip() for item in self.inputs])
        except ScheduleError as exc:
            error = str(exc)
        await self.builder.refresh(interaction, error)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.error("Raid builder modal failed", exc_info=error)
        await self.builder.refresh(interaction, "Something went wrong saving that field. Please try again.")


# ---------- The builder ----------
class RaidBuilderView(ui.View):
    def __init__(self, user_id: int, state: RaidBuilderState, on_publish: PublishHandler) -> None:
        super().__init__(timeout=BUILDER_TIMEOUT)
        self.user_id = user_id
        self.state = state
        self.on_publish = on_publish
        self._sync_buttons()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    def _sync_buttons(self) -> None:
        s = self.state
        self.enchants.label = f"Enchants: {'required' if s.enchants_required else 'not required'}"
        self.enchants.style = discord.ButtonStyle.success if s.enchants_required else discord.ButtonStyle.secondary
        self.consumables.label = f"Consumables: {'required' if s.consumables_required else 'not required'}"
        self.consumables.style = discord.ButtonStyle.success if s.consumables_required else discord.ButtonStyle.secondary
        self.publish.disabled = not s.complete
        for button, done in ((self.title_button, bool(s.title)), (self.description_button, bool(s.description)),
                             (self.date_button, s.first_start is not None), (self.days_button, bool(s.weekdays))):
            button.style = discord.ButtonStyle.primary if done else discord.ButtonStyle.secondary

    async def refresh(self, interaction: discord.Interaction, error: str | None = None) -> None:
        self._sync_buttons()
        await interaction.response.edit_message(content=builder_content(self.state, error),
                                                embed=builder_embed(self.state), view=self)

    async def _ask(self, interaction: discord.Interaction, title: str, inputs: list[ui.TextInput],
                   apply: Callable[[list[str]], None]) -> None:
        await interaction.response.send_modal(FieldModal(self, title, inputs, apply))

    # ----- Row 0: required fields (and duration) -----
    @ui.button(label="Title", emoji="✏️", row=0)
    async def title_button(self, interaction: discord.Interaction, button: ui.Button) -> None:
        def apply(values: list[str]) -> None:
            if not values[0]:
                raise ScheduleError("The title can't be empty")
            self.state.title = values[0]
        await self._ask(interaction, "Raid title", [ui.TextInput(
            label="Title", max_length=100, placeholder="Heroic Raid Night", default=self.state.title)], apply)

    @ui.button(label="Description", emoji="📝", row=0)
    async def description_button(self, interaction: discord.Interaction, button: ui.Button) -> None:
        def apply(values: list[str]) -> None:
            if not values[0]:
                raise ScheduleError("The description can't be empty")
            self.state.description = values[0]
        await self._ask(interaction, "Raid description", [ui.TextInput(
            label="Description", style=discord.TextStyle.paragraph, max_length=1000,
            placeholder="Anything raiders should know", default=self.state.description)], apply)

    @ui.button(label="Date & time", emoji="🗓️", row=0)
    async def date_button(self, interaction: discord.Interaction, button: ui.Button) -> None:
        s = self.state

        def apply(values: list[str]) -> None:
            now = datetime.now(UTC)
            first_date, start_minute = parse_date(values[0], _local_today(s.timezone)), parse_time(values[1])
            start = local_datetime(first_date, start_minute, s.timezone)
            if start + timedelta(minutes=s.duration_minutes) <= now:
                raise ScheduleError("That raid would already be over. Pick a later date or time")
            s.first_date, s.start_minute = first_date, start_minute

        await self._ask(interaction, "First raid", [
            ui.TextInput(label="Date", max_length=20, placeholder="03.12  /  2026-12-03  /  thu  /  tomorrow",
                         default=s.first_date.strftime("%d.%m.%Y") if s.first_date else None),
            ui.TextInput(label=f"Start time (24h, {s.timezone})"[:45], max_length=8, placeholder="19:30",
                         default=format_start(s.start_minute) if s.start_minute is not None else None),
        ], apply)

    @ui.button(label="Repeats on", emoji="🔁", row=0)
    async def days_button(self, interaction: discord.Interaction, button: ui.Button) -> None:
        s = self.state

        def apply(values: list[str]) -> None:
            s.weekdays = parse_days(values[0])

        if s.weekdays:
            default = format_days(s.weekdays)
        elif s.first_date is not None:  # Suggest the weekday of the first raid
            default = format_days(1 << s.first_date.weekday())
        else:
            default = None
        await self._ask(interaction, "Repeats on", [ui.TextInput(
            label="Days of the week", max_length=60, placeholder="Thu, Sun  /  mon-wed  /  weekends  /  daily",
            default=default)], apply)

    @ui.button(label="Duration", emoji="⏱️", row=0)
    async def duration_button(self, interaction: discord.Interaction, button: ui.Button) -> None:
        def apply(values: list[str]) -> None:
            self.state.duration_minutes = parse_duration(values[0])
        await self._ask(interaction, "Duration", [ui.TextInput(
            label="Duration", max_length=16, placeholder="3h  /  2h30m  /  150m",
            default=format_duration(self.state.duration_minutes))], apply)

    # ----- Row 1: optional requirements -----
    @ui.button(label="Item level", emoji="📈", row=1)
    async def ilvl_button(self, interaction: discord.Interaction, button: ui.Button) -> None:
        def apply(values: list[str]) -> None:
            text = values[0]
            if not text or text == "0":
                self.state.min_item_level = None
                return
            if not text.isdigit() or int(text) > 1000:
                raise ScheduleError("Item level must be a number from 0 to 1000 (0 or empty = no minimum)")
            self.state.min_item_level = int(text)
        await self._ask(interaction, "Minimum item level", [ui.TextInput(
            label="Minimum item level (empty = none)", required=False, max_length=4, placeholder="650",
            default=str(self.state.min_item_level) if self.state.min_item_level else None)], apply)

    @ui.button(label="Enchants", row=1)
    async def enchants(self, interaction: discord.Interaction, button: ui.Button) -> None:
        self.state.enchants_required = not self.state.enchants_required
        await self.refresh(interaction)

    @ui.button(label="Consumables", row=1)
    async def consumables(self, interaction: discord.Interaction, button: ui.Button) -> None:
        self.state.consumables_required = not self.state.consumables_required
        await self.refresh(interaction)

    # ----- Row 2: publish / discard -----
    @ui.button(label="Publish", emoji="📢", style=discord.ButtonStyle.success, row=2, disabled=True)
    async def publish(self, interaction: discord.Interaction, button: ui.Button) -> None:
        if not self.state.complete:  # Button is disabled then, but be safe
            await self.refresh(interaction, "Fill in all required fields first")
            return
        if self.state.first_end <= datetime.now(UTC):
            await self.refresh(interaction, "The first raid would already be over. Change the date or time")
            return
        await interaction.response.edit_message(content="Publishing…", embed=None, view=None)
        link = await self.on_publish(interaction, self.state)
        if link is None:  # Bring the draft back so nothing is lost
            await interaction.edit_original_response(
                content=builder_content(self.state, "I couldn't post in that channel. Check my permissions there"),
                embed=builder_embed(self.state), view=self)
            return
        self.stop()
        await interaction.edit_original_response(content=f"✅ Published: {link}")

    @ui.button(label="Discard", emoji="🗑️", style=discord.ButtonStyle.danger, row=2)
    async def discard(self, interaction: discord.Interaction, button: ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Draft discarded.", embed=None, view=None)


def _local_today(tz_name: str) -> date:
    return datetime.now(ZoneInfo(tz_name)).date()
