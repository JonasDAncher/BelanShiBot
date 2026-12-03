"""Who may create events (Eventer, roles from /event config, admins) and manage one (its creator, admins)."""
from __future__ import annotations

import discord
from discord import app_commands

import config


def is_admin(member: discord.Member) -> bool:
    return member.guild_permissions.administrator or member.id == member.guild.owner_id


async def can_create_events(repo, member: discord.Member) -> bool:
    if is_admin(member):
        return True
    allowed = set(await repo.event_roles(member.guild.id))
    return any(role.name == config.EVENT_CREATOR_ROLE or role.id in allowed for role in member.roles)


def can_manage(member: discord.Member, event) -> bool:
    return member.id == event.created_by or is_admin(member)


class NotEventCreator(app_commands.CheckFailure):
    def __init__(self) -> None:
        super().__init__(f"Only members with the **{config.EVENT_CREATOR_ROLE}** role (or another event role) "
                         "and admins can create events.")


def event_creator_only():
    """app_commands check; expects the bot to expose `events` (EventService)."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if isinstance(interaction.user, discord.Member) and await can_create_events(
                interaction.client.events.repo, interaction.user):
            return True
        raise NotEventCreator()

    return app_commands.check(predicate)
