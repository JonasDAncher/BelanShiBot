"""The sign-up message of a /key group (embed, or the newer message format for /keytest) and its buttons."""
from __future__ import annotations

import re

import discord
from discord import ui

from models import DPS_SLOTS, KeyGroup, KeySignup, Role

ROLE_EMOJI = {Role.TANK: "🛡️", Role.HEALER: "💚", Role.DPS: "⚔️"}
FLEX_EMOJI = "♾️"
# Separates the role section from the Flex hint. Short enough not to wrap on phones.
DIVIDER = "─" * 20


def _esc(text: str) -> str:
    return discord.utils.escape_markdown(text)


def run_phrase(group: KeyGroup, *, bold_any: bool) -> str:
    """'a Iron Docks +12 at 20:00' / '**any dungeon** +12' (the 'any' part is made obvious)."""
    if group.any_dungeon:
        dungeon = "**any dungeon**" if bold_any else "any dungeon"
        article = ""
    else:
        dungeon, article = group.dungeon_name, "a "
    level = "any" if group.any_level else group.key_level
    at = f" at {group.time}" if group.time else ""
    return f"{article}{dungeon} +{level}{at}"


# ---------- Rendering (state -> Discord objects) ----------
def _slot(signup: KeySignup, group: KeyGroup) -> tuple[str, str]:
    """(emoji, text) for a taken slot."""
    if group.is_flex(signup.user_id):
        return FLEX_EMOJI, f"*{_esc(signup.name)}* ***(Flex)***"
    return "❌", _esc(signup.name)


def key_title(group: KeyGroup) -> str:
    """'Gala wants to run a Iron Docks +12!'"""
    return f"{_esc(group.creator_name)} wants to run {run_phrase(group, bold_any=False)}!"


def key_colour(group: KeyGroup) -> int:
    if group.any_level:
        return 0x3498DB  # Any level: neutral blue
    level = group.key_level
    return 0x00FF00 if level < 5 else 0xFFFF00 if level <= 7 else 0xFF0000


def _role_lines(group: KeyGroup) -> list[str]:
    """The TANK / HEALER / DPS section."""
    def single(role: Role, open_text: str) -> str:
        if group.capacity(role) == 0:
            return "❌ *Reserved*"
        holders = group.holders(role)
        return " ".join(_slot(holders[0], group)) if holders else open_text

    taken = [("❌", "*Reserved*")] * group.dps_reserved + [_slot(s, group) for s in group.holders(Role.DPS)]
    dps_lines = [
        f"{taken[i][0]} # {i + 1}: {taken[i][1]}" if i < len(taken) else f"⚔️ # {i + 1}: *Open*"
        for i in range(DPS_SLOTS)
    ]
    return [
        "## **TANK**",
        single(Role.TANK, "🛡️ Tank open"),
        "## **HEALER**",
        single(Role.HEALER, "💚 Healer open"),
        "## **DPS**",
        *dps_lines,
    ]


FLEX_HINT = f"{FLEX_EMOJI} Flex: sign up for several roles"
PINGS_HINT = "Want to receive pings? Use /roles and pick which!"


def build_key_embed(group: KeyGroup) -> discord.Embed:
    """Everything is in the description: only there can Discord show # / ## heading sizes."""
    description = "\n".join([f"# {key_title(group)}", group.flavor_text, *_role_lines(group), DIVIDER, FLEX_HINT])
    embed = discord.Embed(description=description[:4096], color=key_colour(group))
    embed.set_footer(text=PINGS_HINT)
    return embed


def build_key_layout(group: KeyGroup, *, buttons: bool = True) -> ui.LayoutView:
    """The same message in Discord's newer format: the ping line on top, a box with the group, then the buttons."""
    view = ui.LayoutView(timeout=None)
    if group.ping_text:
        view.add_item(ui.TextDisplay(group.ping_text))
    view.add_item(ui.Container(
        ui.TextDisplay(f"# {key_title(group)}\n{group.flavor_text}"),
        ui.TextDisplay("\n".join(_role_lines(group))),
        ui.Separator(visible=True),
        ui.TextDisplay(f"{FLEX_HINT}\n-# {PINGS_HINT}"),
        accent_colour=key_colour(group),
    ))
    if buttons:
        for row in key_button_rows(group):
            view.add_item(ui.ActionRow(*row))
    return view


def key_message(group: KeyGroup) -> dict:
    """Arguments for editing the group's message, in whichever format it was posted."""
    if group.layout_v2:
        return {"view": build_key_layout(group)}
    return {"embed": build_key_embed(group), "view": KeyView(group)}


def build_key_content(group: KeyGroup, roles: dict[str, discord.Role]) -> str:
    needs: list[str] = []
    if not group.tank_reserved:
        needs.append(roles[Role.TANK.value].mention)
    if not group.healer_reserved:
        needs.append(roles[Role.HEALER.value].mention)
    if group.dps_needed > 0:
        needs.append(f"{group.dps_needed} x {roles[Role.DPS.value].mention}")
    return (
        f"<@{group.creator_id}> wants to run {run_phrase(group, bold_any=True)}!\n"
        f"They need {' '.join(needs) or 'nothing...?'}"
    )


def build_lock_message(group: KeyGroup) -> str:
    def entry(signup: KeySignup) -> str:
        return f"<@{signup.user_id}>" + (" *(Flex)*" if group.is_flex(signup.user_id) else "")

    def single(role: Role) -> str:
        if group.capacity(role) == 0:
            return "*Reserved*"
        holders = group.holders(role)
        return entry(holders[0]) if holders else "*Open*"

    dps = ["*Reserved*"] * group.dps_reserved + [entry(s) for s in group.holders(Role.DPS)]
    dps += ["*Open*"] * (DPS_SLOTS - len(dps))
    return (
        "Run locked!"
        f"\n🛡️: {single(Role.TANK)}"
        f"\n💚: {single(Role.HEALER)}"
        + "".join(f"\n⚔️ # {i + 1}: {e}" for i, e in enumerate(dps))
    )


# ---------- Persistent buttons ----------
ACTIONS = ("tank", "healer", "dps", "flex", "cancel", "lock")


class KeyButton(ui.DynamicItem[ui.Button], template=r"key:(?P<group>[0-9]+):(?P<action>tank|healer|dps|flex|cancel|lock)"):
    """custom_id carries the group id and the action, so buttons keep working across restarts."""

    def __init__(self, group_id: int, action: str, *, label: str, emoji: str, row: int,
                 disabled: bool = False) -> None:
        super().__init__(ui.Button(label=label, emoji=emoji, row=row, disabled=disabled,
                                   custom_id=f"key:{group_id}:{action}"))
        self.group_id, self.action = group_id, action

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match: re.Match, /):
        return cls(int(match["group"]), match["action"], label=item.label or "", emoji=str(item.emoji or ""),
                   row=0, disabled=item.disabled)

    async def callback(self, interaction: discord.Interaction) -> None:
        service = interaction.client.keys
        if self.action in ("tank", "healer", "dps"):
            await service.role_click(interaction, self.group_id, Role[self.action.upper()])
        elif self.action == "flex":
            await service.flex_click(interaction, self.group_id)
        elif self.action == "cancel":
            await service.cancel(interaction, self.group_id)
        else:
            await service.lock_toggle(interaction, self.group_id)


class FlexOffButton(ui.DynamicItem[ui.Button], template=r"keyflexoff:(?P<group>[0-9]+)"):
    """On the private "Flex mode on" message."""

    def __init__(self, group_id: int) -> None:
        super().__init__(ui.Button(label="Disable flex", emoji="✖️", style=discord.ButtonStyle.secondary,
                                   custom_id=f"keyflexoff:{group_id}"))
        self.group_id = group_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match: re.Match, /):
        return cls(int(match["group"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.keys.flex_off_from_message(interaction, self.group_id)


def key_button_rows(group: KeyGroup) -> list[list[KeyButton]]:
    """Row 1: TANK · HEALER · DPS · FLEX. Row 2: CANCEL · LOCK RUN."""
    gid, locked = group.id, group.locked
    lock = (KeyButton(gid, "lock", label="UN-LOCK", emoji="↩️", row=1) if locked
            else KeyButton(gid, "lock", label="LOCK RUN", emoji="✅", row=1))
    return [
        [KeyButton(gid, "tank", label="TANK", emoji="🛡️", row=0, disabled=locked or group.tank_reserved),
         KeyButton(gid, "healer", label="HEALER", emoji="💚", row=0, disabled=locked or group.healer_reserved),
         KeyButton(gid, "dps", label="DPS", emoji="⚔️", row=0, disabled=locked or group.dps_reserved >= DPS_SLOTS),
         KeyButton(gid, "flex", label="FLEX", emoji=FLEX_EMOJI, row=0, disabled=locked)],
        [KeyButton(gid, "cancel", label="CANCEL", emoji="❌", row=1), lock],
    ]


class KeyView(ui.View):
    """The buttons under an embed-format group."""

    def __init__(self, group: KeyGroup) -> None:
        super().__init__(timeout=None)
        for row in key_button_rows(group):
            for button in row:
                self.add_item(button)


class FlexOffView(ui.View):
    def __init__(self, group_id: int) -> None:
        super().__init__(timeout=None)
        self.add_item(FlexOffButton(group_id))
