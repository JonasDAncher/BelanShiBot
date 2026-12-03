"""When a raid ends, sign-ups lose RaidParticipant (unless in another raid). Built on the Options-flow fakes.

Exercise the raid Options flow (skip / cancel / delete) and the uncapped tanks with fake Discord objects + real MariaDB."""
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
        if mid not in self.messages: raise AssertionError(f"unknown message {mid}")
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
    guild = FakeGuild(id=G, name="Test", owner_id=1, roles=[participant], members={})
    guild.get_member = lambda uid: guild.members.get(uid)
    client = SimpleNamespace(get_channel=lambda cid: channel, get_guild=lambda gid: guild, db=db)
    import raids.service as svc
    async def ensure(g): return participant
    svc.ensure_raid_role = ensure
    cog = Raids.__new__(Raids); cog.bot = client; cog.repo = repo; cog.service = RaidService(client, repo)
    client.raids = cog.service
    mk = lambda uid: guild.members.setdefault(uid, FakeMember(uid, guild))

    async def new_raid(title, days):
        now = datetime.now(UTC)
        d = RaidDraft(title, "", None, False, False, 23 * 60 + 59, 60, days)
        s, e = occurrence_at(d.start_minute, d.duration_minutes, d.weekdays, "Europe/Copenhagen", now)
        eid = await repo.create_event(guild_id=G, channel_id=CH, timezone="Europe/Copenhagen", draft=d, start=s, end=e, user_id=2)
        ev = await repo.get_event(eid); msg = await cog.service.post(ev)
        return await repo.get_event(eid), msg

    a, msg_a = await new_raid("Raid night A", 0b1111111)
    b, msg_b = await new_raid("Raid night B", 0b1111111)
    for uid, ev, msg in ((10, a, msg_a), (11, a, msg_a), (12, a, msg_a), (12, b, msg_b)):
        await RaidRoleButton(ev.id, Role.DPS).callback(Interaction(client, mk(uid), msg))
    has = lambda: {u: participant in guild.members[u].roles for u in (10, 11, 12)}
    check("before the end: all three have RaidParticipant", has() == {10: True, 11: True, 12: True}, str(has()))

    # Raid A ends: pretend its end time has passed and run one tick of the background loop
    await db.execute("UPDATE raid_events SET occurrence_end = UTC_TIMESTAMP() - INTERVAL 1 SECOND WHERE id=%s", (a.id,))
    await Raids.rollover_loop.coro(cog)
    after = await repo.get_event(a.id)
    check("raid A ends: its sign-ups lose the role, 12 keeps it (still in raid B)", has() == {10: False, 11: False, 12: True}, str(has()))
    check("raid A ends: next date, fresh sign-up, old one deleted",
          after.cycle == a.cycle + 1 and after.message_id != msg_a.id and msg_a.deleted)

    # Sign up again for A's next date -> role comes back
    await RaidRoleButton(a.id, Role.TANK).callback(Interaction(client, guild.members[10], channel.messages[after.message_id]))
    check("signing up again gives the role back", participant in guild.members[10].roles)

    # Bot was offline when B ended (2 days ago): first tick after start-up still releases
    await db.execute("UPDATE raid_events SET occurrence_end = UTC_TIMESTAMP() - INTERVAL 2 DAY WHERE id=%s", (b.id,))
    await Raids.rollover_loop.coro(cog)
    check("raid B ended while the bot was off: role removed on the first check", has() == {10: True, 11: False, 12: False}, str(has()))
    await db.close()
import v2adapter  # noqa: E402  Reads newer-format messages like the old embed, so the checks stay the same
v2adapter.install(globals())
asyncio.run(main())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
