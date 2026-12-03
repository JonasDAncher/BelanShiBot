"""Who may create events (the role set with /event config, and admins) and manage one (its creator, admins)."""
from __future__ import annotations

import discord
from discord import app_commands


def is_admin(member: discord.Member) -> bool:
    return member.guild_permissions.administrator or member.id == member.guild.owner_id


async def can_create_events(repo, member: discord.Member) -> bool:
    if is_admin(member):
        return True
    role_id = await repo.creator_role(member.guild.id)
    return role_id is not None and any(role.id == role_id for role in member.roles)


def can_manage(member: discord.Member, event) -> bool:
    return member.id == event.created_by or is_admin(member)


class NotEventCreator(app_commands.CheckFailure):
    def __init__(self) -> None:
        super().__init__("Only admins and members with the event role can create events. "
                         "Admins choose that role with `/event config role`.")


def event_creator_only():
    """app_commands check; expects the bot to expose `events` (EventService)."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if isinstance(interaction.user, discord.Member) and await can_create_events(
                interaction.client.events.repo, interaction.user):
            return True
        raise NotEventCreator()

    return app_commands.check(predicate)
