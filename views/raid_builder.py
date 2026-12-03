"""Step-by-step raid builder and editor: a private draft with one button per field and a Publish / Save button."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import ui

from raids.entities import RaidEvent
from raids.schedule import (
    UTC, ScheduleError, format_days, format_duration, format_start, local_datetime, occurrence_at, parse_date,
    parse_days, parse_duration, parse_time,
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
    # ----- Editing an existing raid -----
    event_id: int | None = None
    original_schedule: tuple[int, int, int] | None = None  # (start_minute, weekdays, duration) when opened
    date_touched: bool = False  # The officer set Date & time explicitly

    @classmethod
    def from_event(cls, event: RaidEvent) -> "RaidBuilderState":
        """An editor pre-filled with a raid's current values; the date is that of its current/next raid."""
        return cls(
            timezone=event.timezone, channel_id=event.channel_id, title=event.title,
            description=event.description or None,
            first_date=event.occurrence_start.astimezone(ZoneInfo(event.timezone)).date(),
            start_minute=event.start_minute, weekdays=event.weekdays, duration_minutes=event.duration_minutes,
            min_item_level=event.min_item_level, enchants_required=event.enchants_required,
            consumables_required=event.consumables_required, event_id=event.id,
            original_schedule=(event.start_minute, event.weekdays, event.duration_minutes),
        )

    @property
    def editing(self) -> bool:
        return self.event_id is not None

    @property
    def schedule_changed(self) -> bool:
        return (self.start_minute, self.weekdays, self.duration_minutes) != self.original_schedule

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

    def planned(self, now: datetime | None = None) -> tuple[datetime, datetime] | None:
        """When the (next) raid will be once saved.

        New raid, or Date & time set explicitly: exactly that date and time.
        Editing with only the start time, days or duration changed: the next raid on the new schedule.
        Editing anything else: the current date stays (`first_date`, unchanged).
        """
        if self.editing and not self.date_touched and self.schedule_changed and self.complete:
            return occurrence_at(self.start_minute, self.duration_minutes, self.weekdays, self.timezone,
                                 now or datetime.now(UTC))
        start = self.first_start
        return None if start is None else (start, start + timedelta(minutes=self.duration_minutes))


# Saves the raid (posting or updating its sign-up). Returns (done, text): the final message to show,
# or (False, error) to bring the draft back with that error.
PublishHandler = Callable[[discord.Interaction, RaidBuilderState], Awaitable[tuple[bool, str]]]


# ---------- Rendering ----------
def builder_content(state: RaidBuilderState, error: str | None = None) -> str:
    """The instructions above the preview."""
    checks = " · ".join(f"{'✅' if done else '⬜'} {name}" for name, done in state.checklist())
    if state.editing:
        text = (f"**Editing raid #{state.event_id}**: change any field with the buttons below, "
                "then press **Save changes**. Sign-ups are kept.")
        if not state.complete:
            text += f"\nRequired: {checks}"
    else:
        text = ("**New raid**: fill in each field with the buttons below, then press **Publish**.\n"
                f"Required: {checks}")
    if error:
        text += f"\n⚠️ {error}"
    return text


def preview_box(state: RaidBuilderState, signups: list | None = None) -> ui.Container:
    """The sign-up exactly as it will be posted (same box, same places), with placeholders for what's missing."""
    from views.raid import raid_box, schedule_text  # views.raid imports this module lazily too

    planned = state.planned()
    if planned is not None:
        when = schedule_text(planned[0], planned[1], state.duration_minutes)
        active = planned[0] <= datetime.now(UTC) < planned[1]
    else:
        date_part = (f"Date not set, {format_start(state.start_minute)}" if state.start_minute is not None
                     else "*Date & time not set*")
        when = f"🗓️ {date_part}\n⏱️ {format_duration(state.duration_minutes)}"
        active = False
    body = when + f"\n\n{state.description or '*No description yet*'}"
    repeats = f"Repeats {format_days(state.weekdays)}" if state.weekdays else "*Repeats on not set*"
    prefix = f"Raid #{state.event_id} • " if state.editing else ""
    footer = (f"{prefix}{repeats} • Posted in <#{state.channel_id}> • Times are {state.timezone} time • "
              "Preview, only you can see this")
    if not state.complete:
        colour = discord.Colour.light_grey()
    else:
        colour = discord.Colour.green() if active else discord.Colour.blurple()
    title = f"{'🟢 ' if active else ''}{state.title or 'Title not set'}"
    return raid_box(state, signups or [], title=title, body=body, footer=footer, colour=colour)


def _status(text: str) -> ui.LayoutView:
    """A draft message reduced to one line (publishing…, published, discarded)."""
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.TextDisplay(text))
    return view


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
class RaidBuilderView(ui.LayoutView):
    """Instructions on top, the preview box, then the field buttons (Discord's newer message format)."""

    def __init__(self, user_id: int, state: RaidBuilderState, on_publish: PublishHandler,
                 signups: list | None = None) -> None:
        super().__init__(timeout=BUILDER_TIMEOUT)
        self.user_id = user_id
        self.state = state
        self.on_publish = on_publish
        self.signups = signups or []  # Shown in the preview when editing
        self._render()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    def _button(self, label: str, emoji: str | None, handler, *, style=discord.ButtonStyle.secondary,
                disabled: bool = False) -> ui.Button:
        button = ui.Button(label=label, emoji=emoji, style=style, disabled=disabled)

        async def callback(interaction: discord.Interaction) -> None:
            await handler(interaction)

        button.callback = callback
        return button

    def _render(self, error: str | None = None) -> None:
        """Rebuild the whole draft from the state."""
        s = self.state
        done = discord.ButtonStyle.primary
        todo = discord.ButtonStyle.secondary
        on, off = discord.ButtonStyle.success, discord.ButtonStyle.secondary
        self.clear_items()
        self.add_item(ui.TextDisplay(builder_content(s, error)))
        self.add_item(preview_box(s, self.signups))
        self.add_item(ui.ActionRow(
            self._button("Title", "✏️", self._title, style=done if s.title else todo),
            self._button("Description", "📝", self._description, style=done if s.description else todo),
            self._button("Date & time", "🗓️", self._date, style=done if s.first_start is not None else todo),
            self._button("Repeats on", "🔁", self._days, style=done if s.weekdays else todo),
            self._button("Duration", "⏱️", self._duration),
        ))
        self.add_item(ui.ActionRow(
            self._button(f"Item level: {s.min_item_level}+" if s.min_item_level else "Item level", "📈", self._ilvl,
                         style=done if s.min_item_level else todo),
            self._button(f"Enchants: {'required' if s.enchants_required else 'not required'}", None,
                         self._enchants, style=on if s.enchants_required else off),
            self._button(f"Consumables: {'required' if s.consumables_required else 'not required'}", None,
                         self._consumables, style=on if s.consumables_required else off),
        ))
        self.add_item(ui.ActionRow(
            self._button("Save changes" if s.editing else "Publish", "💾" if s.editing else "📢", self._publish,
                         style=discord.ButtonStyle.success, disabled=not s.complete),
            self._button("Discard changes" if s.editing else "Discard", "🗑️", self._discard,
                         style=discord.ButtonStyle.danger),
        ))

    async def refresh(self, interaction: discord.Interaction, error: str | None = None) -> None:
        self._render(error)
        await interaction.response.edit_message(view=self)

    async def _ask(self, interaction: discord.Interaction, title: str, inputs: list[ui.TextInput],
                   apply: Callable[[list[str]], None]) -> None:
        await interaction.response.send_modal(FieldModal(self, title, inputs, apply))

    # ----- Row 1: required fields (and duration) -----
    async def _title(self, interaction: discord.Interaction) -> None:
        def apply(values: list[str]) -> None:
            if not values[0]:
                raise ScheduleError("The title can't be empty")
            self.state.title = values[0]
        await self._ask(interaction, "Raid title", [ui.TextInput(
            label="Title", max_length=100, placeholder="Heroic Raid Night", default=self.state.title)], apply)

    async def _description(self, interaction: discord.Interaction) -> None:
        def apply(values: list[str]) -> None:
            if not values[0]:
                raise ScheduleError("The description can't be empty")
            self.state.description = values[0]
        await self._ask(interaction, "Raid description", [ui.TextInput(
            label="Description", style=discord.TextStyle.paragraph, max_length=1000,
            placeholder="Anything raiders should know", default=self.state.description)], apply)

    async def _date(self, interaction: discord.Interaction) -> None:
        s = self.state

        def apply(values: list[str]) -> None:
            now = datetime.now(UTC)
            first_date, start_minute = parse_date(values[0], _local_today(s.timezone)), parse_time(values[1])
            start = local_datetime(first_date, start_minute, s.timezone)
            if start + timedelta(minutes=s.duration_minutes) <= now:
                raise ScheduleError("That raid would already be over. Pick a later date or time")
            s.first_date, s.start_minute, s.date_touched = first_date, start_minute, True

        await self._ask(interaction, "Next raid" if s.editing else "First raid", [
            ui.TextInput(label="Date", max_length=20, placeholder="03.12  /  2026-12-03  /  thu  /  tomorrow",
                         default=s.first_date.strftime("%d.%m.%Y") if s.first_date else None),
            ui.TextInput(label=f"Start time (24h, {s.timezone})"[:45], max_length=8, placeholder="19:30",
                         default=format_start(s.start_minute) if s.start_minute is not None else None),
        ], apply)

    async def _days(self, interaction: discord.Interaction) -> None:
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

    async def _duration(self, interaction: discord.Interaction) -> None:
        def apply(values: list[str]) -> None:
            self.state.duration_minutes = parse_duration(values[0])
        await self._ask(interaction, "Duration", [ui.TextInput(
            label="Duration", max_length=16, placeholder="3h  /  2h30m  /  150m",
            default=format_duration(self.state.duration_minutes))], apply)

    # ----- Row 2: optional requirements -----
    async def _ilvl(self, interaction: discord.Interaction) -> None:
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

    async def _enchants(self, interaction: discord.Interaction) -> None:
        self.state.enchants_required = not self.state.enchants_required
        await self.refresh(interaction)

    async def _consumables(self, interaction: discord.Interaction) -> None:
        self.state.consumables_required = not self.state.consumables_required
        await self.refresh(interaction)

    # ----- Row 3: publish / discard -----
    async def _publish(self, interaction: discord.Interaction) -> None:
        if not self.state.complete:  # Button is disabled then, but be safe
            await self.refresh(interaction, "Fill in all required fields first")
            return
        if self.state.planned()[1] <= datetime.now(UTC):
            await self.refresh(interaction, "That raid would already be over. Change the date or time")
            return
        await interaction.response.edit_message(view=_status("Saving…" if self.state.editing else "Publishing…"))
        done, text = await self.on_publish(interaction, self.state)
        if not done:  # Bring the draft back so nothing is lost
            self._render(text)
            await interaction.edit_original_response(view=self)
            return
        self.stop()
        await interaction.edit_original_response(view=_status(text))

    async def _discard(self, interaction: discord.Interaction) -> None:
        self.stop()
        text = "Changes discarded; the raid is unchanged." if self.state.editing else "Draft discarded."
        await interaction.response.edit_message(view=_status(text))


def _local_today(tz_name: str) -> date:
    return datetime.now(ZoneInfo(tz_name)).date()
