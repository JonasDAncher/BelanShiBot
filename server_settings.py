"""Reads servers.toml: which commands go on which servers, /key channels, and servers to skip in checks."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

import discord
from discord import app_commands

log = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).with_name("servers.toml")
DEFAULT_SERVER = "test"  # Where commands missing from the file go


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class ChannelRule:
    """Restricts /key to a single channel in a given server."""
    channel_id: int
    wrong_channel_message: str


@dataclass(frozen=True)
class Scope:
    """`guild_ids is None` means global."""
    guild_ids: frozenset[int] | None

    @property
    def is_global(self) -> bool:
        return self.guild_ids is None

    def includes(self, guild_id: int) -> bool:
        return self.guild_ids is None or guild_id in self.guild_ids


@dataclass(frozen=True)
class ServerSettings:
    servers: dict[str, int]
    commands: dict[str, Scope]
    key_channels: dict[int, ChannelRule]
    skip_checks: frozenset[int]

    def scope_for(self, command: str) -> Scope:
        if command in self.commands:
            return self.commands[command]
        return Scope(frozenset({self.servers[DEFAULT_SERVER]}))

    def known_guild_ids(self) -> set[int]:
        """Every server named in the file, so commands removed from a server get cleared there."""
        ids = set(self.servers.values())
        for scope in self.commands.values():
            ids |= scope.guild_ids or set()
        return ids


def load(path: Path = CONFIG_PATH) -> ServerSettings:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SettingsError(f"{path.name} is missing") from None
    except tomllib.TOMLDecodeError as e:
        raise SettingsError(f"{path.name} is not valid TOML: {e}") from None

    servers: dict[str, int] = {}
    for name, value in data.get("servers", {}).items():
        if not isinstance(value, int):
            raise SettingsError(f"[servers] {name} must be a server ID (a number), got {value!r}")
        servers[name] = value
    if DEFAULT_SERVER not in servers:
        raise SettingsError(f"[servers] must define '{DEFAULT_SERVER}' (used for unlisted commands)")

    def resolve(where: str, entry) -> int:
        """A server name from [servers], or a raw server ID."""
        if isinstance(entry, int):
            return entry
        if isinstance(entry, str) and entry in servers:
            return servers[entry]
        raise SettingsError(f"{where}: unknown server {entry!r} (add it under [servers])")

    commands: dict[str, Scope] = {}
    for command, value in data.get("commands", {}).items():
        if value == "global":
            commands[command] = Scope(None)
        elif isinstance(value, list):
            commands[command] = Scope(frozenset(resolve(f"[commands] {command}", e) for e in value))
        else:
            raise SettingsError(f"[commands] {command} must be \"global\" or a list of servers, got {value!r}")

    key_channels: dict[int, ChannelRule] = {}
    for server, rule in data.get("key_channels", {}).items():
        where = f"[key_channels] {server}"
        if not isinstance(rule, dict) or not isinstance(rule.get("channel"), int):
            raise SettingsError(f'{where} must look like {{ channel = 123..., message = "Wrong channel" }}')
        guild_id = resolve(where, int(server) if server.isdigit() else server)
        key_channels[guild_id] = ChannelRule(rule["channel"], str(rule.get("message", "Wrong channel")))

    skip = data.get("startup_checks", {}).get("skip", [])
    if not isinstance(skip, list):
        raise SettingsError("[startup_checks] skip must be a list of servers")
    skip_checks = frozenset(resolve("[startup_checks] skip", e) for e in skip)
    return ServerSettings(servers, commands, key_channels, skip_checks)


def apply(tree: app_commands.CommandTree, scopes: ServerSettings,
          missing_ok: frozenset[str] = frozenset()) -> list[str]:
    """Move every globally added command to the servers servers.toml says it belongs on.

    Cogs add their commands globally; this is the single place that decides where they end up.
    Returns warnings about servers.toml (commands in `missing_ok` may be listed without being loaded).
    """
    warnings: list[str] = []
    loaded = {cmd.name for cmd in tree.get_commands()}
    for name in sorted(scopes.commands.keys() - loaded - missing_ok):
        warnings.append(f"servers.toml lists /{name}, but no loaded extension provides it")

    for command in tree.get_commands():
        scope = scopes.scope_for(command.name)
        if command.name not in scopes.commands:
            warnings.append(f"/{command.name} is not in servers.toml [commands]; registering it on the "
                            f"'{DEFAULT_SERVER}' server only")
        if scope.is_global:
            log.info("/%s: global", command.name)
            continue
        tree.remove_command(command.name)
        for guild_id in sorted(scope.guild_ids):
            tree.add_command(command, guild=discord.Object(id=guild_id))
        log.info("/%s: servers %s", command.name, ", ".join(map(str, sorted(scope.guild_ids))) or "none (disabled)")
    for warning in warnings:
        log.warning(warning)
    return warnings
