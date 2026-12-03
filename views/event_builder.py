"""Step-by-step event builder/editor: a private draft showing the event exactly as it will be posted."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import ui

from events.entities import Event, EventSignup
from raids.schedule import (
    UTC, ScheduleError, format_duration, format_start, local_datetime, parse_date, parse_duration, parse_time,
)
from views.raid import schedule_text
from views.raid_builder import BUILDER_TIMEOUT, FieldModal, _local_today, _status

DEFAULT_DURATION = 2 * 60  # Minutes


@dataclass
class EventBuilderState:
    """Everything filled in so far. Title, description and date & time are required."""
    timezone: str
    channel_id: int
    creator_name: str
    title: str | None = None
    description: str | None = None
    day: date | None = None  # Date of the event
    start_minute: int | None = None
    duration_minutes: int = DEFAULT_DURATION
    event_id: int | None = None  # Set when editing an existing event

    @classmethod
    def from_event(cls, event: Event) -> "EventBuilderState":
        local = event.start_at.astimezone(ZoneInfo(event.timezone))
        return cls(timezone=event.timezone, channel_id=event.channel_id, creator_name=event.creator_name,
                   title=event.title, description=event.description, day=local.date(),
                   start_minute=local.hour * 60 + local.minute, duration_minutes=event.duration_minutes,
                   event_id=event.id)

    @property
    def editing(self) -> bool:
        return self.event_id is not None

    def checklist(self) -> list[tuple[str, bool]]:
        return [("Title", bool(self.title)), ("Description", bool(self.description)),
                ("Date & time", self.day is not None and self.start_minute is not None)]

    @property
    def complete(self) -> bool:
        return all(done for _, done in self.checklist())

    @property
    def start_at(self) -> datetime | None:
        if self.day is None or self.start_minute is None:
            return None
        return local_datetime(self.day, self.start_minute, self.timezone)

    @property
    def end_at(self) -> datetime | None:
        start = self.start_at
        return None if start is None else start + timedelta(minutes=self.duration_minutes)


# Saves the event (posting or updating it). Returns (done, text): the final message, or (False, error)
PublishHandler = Callable[[discord.Interaction, EventBuilderState], Awaitable[tuple[bool, str]]]


def builder_content(state: EventBuilderState, error: str | None = None) -> str:
    checks = " · ".join(f"{'✅' if done else '⬜'} {name}" for name, done in state.checklist())
    if state.editing:
        text = (f"**Editing event #{state.event_id}**: change any field with the buttons below, then press "
                "**Save changes**. Sign-ups are kept.")
        if not state.complete:
            text += f"\nRequired: {checks}"
    else:
        text = ("**New event**: fill in each field with the buttons below, then press **Publish**.\n"
                f"Required: {checks}")
    if error:
        text += f"\n⚠️ {error}"
    return text


def preview_box(state: EventBuilderState, signups: list[EventSignup] | None = None) -> ui.Container:
    """The event exactly as it will be posted, with placeholders for what's missing."""
    from views.event import event_box

    start, end = state.start_at, state.end_at
    if start is not None:
        when = schedule_text(start, end, state.duration_minutes, noun="Event")
        active = start <= datetime.now(UTC) < end
    else:
        date_part = (f"Date not set, {format_start(state.start_minute)}" if state.start_minute is not None
                     else "*Date & time not set*")
        when = f"🗓️ {date_part}\n⏱️ {format_duration(state.duration_minutes)}"
        active = False
    body = when + f"\n\n{state.description or '*No description yet*'}"
    prefix = f"Event #{state.event_id} • " if state.editing else ""
    footer = (f"{prefix}Hosted by {discord.utils.escape_markdown(state.creator_name)} • Posted in <#{state.channel_id}> • "
              f"Times are {state.timezone} time • Preview, only you can see this")
    if not state.complete:
        colour = discord.Colour.light_grey()
    else:
        colour = discord.Colour.green() if active else discord.Colour.blurple()
    title = f"{'🟢 ' if active else ''}{state.title or 'Title not set'}"
    return event_box(title=title, body=body, signups=signups or [], footer=footer, colour=colour)


class EventBuilderView(ui.LayoutView):
    """Instructions on top, the preview, then the field buttons (Discord's newer message format)."""

    def __init__(self, user_id: int, state: EventBuilderState, on_publish: PublishHandler,
                 signups: list[EventSignup] | None = None) -> None:
        super().__init__(timeout=BUILDER_TIMEOUT)
        self.user_id, self.state, self.on_publish = user_id, state, on_publish
        self.signups = signups or []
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
        s = self.state
        done, todo = discord.ButtonStyle.primary, discord.ButtonStyle.secondary
        self.clear_items()
        self.add_item(ui.TextDisplay(builder_content(s, error)))
        self.add_item(preview_box(s, self.signups))
        self.add_item(ui.ActionRow(
            self._button("Title", "✏️", self._title, style=done if s.title else todo),
            self._button("Description", "📝", self._description, style=done if s.description else todo),
            self._button("Date & time", "🗓️", self._date, style=done if s.start_at is not None else todo),
            self._button("Duration", "⏱️", self._duration),
        ))
        self.add_item(ui.ActionRow(
            self._button("Save changes" if s.editing else "Publish", "💾" if s.editing else "📢", self._publish,
                         style=discord.ButtonStyle.success, disabled=not s.complete),
            self._button("Discard changes" if s.editing else "Discard", "🗑️", self._discard,
                         style=discord.ButtonStyle.danger),
        ))

    async def refresh(self, interaction: discord.Interaction, error: str | None = None) -> None:
        """Called by FieldModal after a field was filled in."""
        self._render(error)
        await interaction.response.edit_message(view=self)

    async def _ask(self, interaction: discord.Interaction, title: str, inputs: list[ui.TextInput], apply) -> None:
        await interaction.response.send_modal(FieldModal(self, title, inputs, apply))

    async def _title(self, interaction: discord.Interaction) -> None:
        def apply(values: list[str]) -> None:
            if not values[0]:
                raise ScheduleError("The title can't be empty")
            self.state.title = values[0]
        await self._ask(interaction, "Event title", [ui.TextInput(
            label="Title", max_length=100, placeholder="Guild meeting", default=self.state.title)], apply)

    async def _description(self, interaction: discord.Interaction) -> None:
        def apply(values: list[str]) -> None:
            if not values[0]:
                raise ScheduleError("The description can't be empty")
            self.state.description = values[0]
        await self._ask(interaction, "Event description", [ui.TextInput(
            label="Description", style=discord.TextStyle.paragraph, max_length=1500,
            placeholder="What, where, anything people should know", default=self.state.description)], apply)

    async def _date(self, interaction: discord.Interaction) -> None:
        s = self.state

        def apply(values: list[str]) -> None:
            day, start_minute = parse_date(values[0], _local_today(s.timezone)), parse_time(values[1])
            if local_datetime(day, start_minute, s.timezone) + timedelta(minutes=s.duration_minutes) <= datetime.now(UTC):
                raise ScheduleError("That event would already be over. Pick a later date or time")
            s.day, s.start_minute = day, start_minute

        await self._ask(interaction, "Date & time", [
            ui.TextInput(label="Date", max_length=20, placeholder="03.12  /  2026-12-03  /  thu  /  tomorrow",
                         default=s.day.strftime("%d.%m.%Y") if s.day else None),
            ui.TextInput(label=f"Start time (24h, {s.timezone})"[:45], max_length=8, placeholder="19:30",
                         default=format_start(s.start_minute) if s.start_minute is not None else None),
        ], apply)

    async def _duration(self, interaction: discord.Interaction) -> None:
        def apply(values: list[str]) -> None:
            self.state.duration_minutes = parse_duration(values[0])
        await self._ask(interaction, "Duration", [ui.TextInput(
            label="Duration", max_length=16, placeholder="2h  /  1h30m  /  90m",
            default=format_duration(self.state.duration_minutes))], apply)

    async def _publish(self, interaction: discord.Interaction) -> None:
        if not self.state.complete:
            await self.refresh(interaction, "Fill in all required fields first")
            return
        if self.state.end_at <= datetime.now(UTC):
            await self.refresh(interaction, "That event would already be over. Change the date or time")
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
        text = "Changes discarded; the event is unchanged." if self.state.editing else "Draft discarded."
        await interaction.response.edit_message(view=_status(text))
