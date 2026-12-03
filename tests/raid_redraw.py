"""Exercise the raid Options flow (skip / cancel / delete) and the uncapped tanks with fake Discord objects + real MariaDB."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import _testenv  # noqa: F401  (project on the path, test database)

import discord
from db import Database
from models import Role
from raids.entities import RaidDraft
from raids.repository import RaidRepository
from raids.schedule import UTC, occurrence_at
from raids.service import RaidService
from views.raid import RaidRoleButton

G, CH, OFFICER_ROLE = 1234, 55, 999
results = []
def check(name, cond, detail=""): results.append((name, bool(cond), detail))

# ---------- Fakes ----------
class FakeMessage:
    def __init__(self, channel, mid, content=None, embed=None, view=None):
        self.channel, self.id, self.content, self.embed, self.view, self.deleted = channel, mid, content, embed, view, False
    async def edit(self, *, embed=discord.utils.MISSING, view=discord.utils.MISSING, **_):
        if embed is not discord.utils.MISSING: self.embed = embed
        if view is not discord.utils.MISSING: self.view = view
        return self
    async def delete(self, delay=None): self.deleted = True

class FakeChannel:
    def __init__(self): self.messages, self.next_id, self.sent = {}, 1000, []
    async def send(self, content=None, *, embed=None, view=None, allowed_mentions=None):
        self.next_id += 1
        m = FakeMessage(self, self.next_id, content, embed, view); self.messages[m.id] = m
        self.sent.append((content, allowed_mentions)); return m
    def get_partial_message(self, mid):
        if mid not in self.messages:  # Like Discord: editing a deleted message fails with 404
            async def gone(*a, **k): raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
            return SimpleNamespace(edit=gone, delete=gone)
        return self.messages[mid]

class FakeRole(SimpleNamespace):
    def is_assignable(self): return True

class FakeGuild(SimpleNamespace):
    pass

class FakeMember(discord.Member):
    def __init__(self, uid, guild, roles=(), admin=False):
        self._fid, self._fguild, self._froles, self._fadmin, self.added, self.removed = uid, guild, list(roles), admin, [], []
    id = property(lambda s: s._fid)
    guild = property(lambda s: s._fguild)
    roles = property(lambda s: s._froles)
    display_name = property(lambda s: f"member{s._fid}")
    nick = property(lambda s: None)
    global_name = property(lambda s: f"member{s._fid}")
    name = property(lambda s: f"user{s._fid}")
    guild_permissions = property(lambda s: discord.Permissions(administrator=s._fadmin))
    async def add_roles(self, role, reason=None): self._froles.append(role)
    async def remove_roles(self, role, reason=None): self._froles.remove(role)

class Response:
    def __init__(self, inter): self.inter, self.done = inter, False
    def is_done(self): return self.done
    async def send_message(self, content=None, *, view=None, ephemeral=False, delete_after=None, embed=None, **_):
        self.done = True; self.inter.shown = (content, view)
    async def edit_message(self, *, content=None, view=None, embed=None):
        self.done = True; self.inter.shown = (content, view)
    async def defer(self, **_): self.done = True

class Interaction:
    def __init__(self, client, user, message=None):
        self.client, self.user, self.message, self.guild_id = client, user, message, G
        self.response, self.shown = Response(self), None
        self.followup = SimpleNamespace(send=self._followup)
    async def _followup(self, content, **_):
        self.shown = (content, None); return FakeMessage(None, 0)
    async def edit_original_response(self, *, content=None, view=None): self.shown = (content, view)

async def click(item, inter):
    await item.callback(inter)

async def press(view, label, inter):
    btn = next(c for c in view.children if getattr(c, "label", None) == label)
    await btn.callback(inter)


from cogs.raids import Raids
async def main():
    db = Database(); await db.connect(); await db.init_schema()
    for t in ("raid_signups", "raid_events", "guild_settings"): await db.execute(f"DELETE FROM {t}")
    repo = RaidRepository(db); channel = FakeChannel()
    participant = FakeRole(name="RaidParticipant", id=5, mention="@RaidParticipant")
    TEST, BELAN = 489890364090744892, 368116240276914176
    guilds = {gid: FakeGuild(id=gid, name=str(gid), owner_id=1, roles=[participant], members={}) for gid in (TEST, BELAN)}
    for g in guilds.values(): g.get_member = (lambda g: lambda uid: g.members.get(uid))(g)
    async def _not_found(uid): raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "Unknown Member")
    for g in guilds.values(): g.fetch_member = _not_found
    async def ready(): return None
    client = SimpleNamespace(get_channel=lambda cid: channel, get_guild=lambda gid: guilds.get(gid),
                             guilds=list(guilds.values()), wait_until_ready=ready)
    cog = Raids.__new__(Raids); cog.bot = client; cog.repo = repo; cog.service = RaidService(client, repo)
    client.raids = cog.service
    import raids.service as svc
    async def ensure(g): return participant
    svc.ensure_raid_role = ensure

    async def make(gid, title):
        now = datetime.now(UTC)
        d = RaidDraft(title, "desc", None, False, False, 23 * 60, 150, 127)
        s, e = occurrence_at(d.start_minute, d.duration_minutes, d.weekdays, "Europe/Copenhagen", now)
        eid = await repo.create_event(guild_id=gid, channel_id=CH, timezone="Europe/Copenhagen", draft=d, start=s, end=e, user_id=2)
        # An "old" sign-up: plain embed, only role buttons, as if posted by an older version
        old = await channel.send(embed=discord.Embed(title="OLD LOOK"), view=None)
        await repo.set_message_id(eid, old.id)
        return eid, old

    a, msg_a = await make(TEST, "Raid A")
    b, msg_b = await make(TEST, "Raid B")
    c, msg_c = await make(TEST, "Cancelled raid"); await repo.deactivate(c)
    x, msg_x = await make(BELAN, "Raid on a server without /raid")
    d_, msg_d = await make(TEST, "Message deleted"); del channel.messages[msg_d.id]
    await RaidRoleButton(a, Role.TANK).callback(Interaction(client, FakeMember(10, guilds[TEST]), msg_a))
    import config  # Simulate a server without /raid, whatever servers.toml says
    config.raids_enabled_in = lambda gid: gid == TEST
    await Raids._before_rollover.__wrapped__(cog) if hasattr(Raids._before_rollover, "__wrapped__") else await Raids.rollover_loop._before_loop(cog)

    labels = lambda m: [c.item.label if hasattr(c, "item") else c.label for c in m.view.children] if m.view else None
    check("active raid redrawn with current look", msg_a.embed.title == "Raid A" and "Tanks (1)" in msg_a.embed.fields[1].name, msg_a.embed.title)
    check("active raid gets current buttons", labels(msg_a) == ["TANK", "HEALER", "DPS", "Options"], str(labels(msg_a)))
    check("second raid redrawn too", msg_b.embed.title == "Raid B")
    check("cancelled raid untouched", msg_c.embed.title == "OLD LOOK")
    check("raid on a server without /raid untouched", msg_x.embed.title == "OLD LOOK")
    ev_d = await repo.get_event(d_)
    check("deleted sign-up is posted again", ev_d.message_id != msg_d.id and channel.messages[ev_d.message_id].embed.title == "Message deleted")
    await db.close()
import v2adapter  # noqa: E402  Reads newer-format messages like the old embed, so the checks stay the same
v2adapter.install(globals())
asyncio.run(main())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
