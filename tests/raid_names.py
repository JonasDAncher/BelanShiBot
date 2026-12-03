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
from raids.service import display_name

class Person(FakeMember):
    def __init__(self, uid, guild, nick=None, global_name=None, username=None):
        super().__init__(uid, guild); self._n, self._g, self._u = nick, global_name, username or f"user{uid}"
    nick = property(lambda s: s._n)
    global_name = property(lambda s: s._g)
    name = property(lambda s: s._u)
    display_name = property(lambda s: s._n or s._g or s._u)

async def main():
    db = Database(); await db.connect(); await db.init_schema()
    for t in ("raid_signups", "raid_events", "guild_settings"): await db.execute(f"DELETE FROM {t}")
    repo = RaidRepository(db); channel = FakeChannel()
    participant = FakeRole(name="RaidParticipant", id=5, mention="@RaidParticipant")
    TEST = 489890364090744892
    guild = FakeGuild(id=TEST, name="Testytesti", owner_id=1, roles=[participant], members={})
    guild.get_member = lambda uid: guild.members.get(uid)
    fetched = {}
    async def fetch_member(uid):
        if uid in fetched: return fetched[uid]
        raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "Unknown Member")
    guild.fetch_member = fetch_member
    async def ready(): return None
    client = SimpleNamespace(get_channel=lambda cid: channel, get_guild=lambda gid: guild if gid == TEST else None,
                             guilds=[guild], wait_until_ready=ready)
    cog = Raids.__new__(Raids); cog.bot = client; cog.repo = repo; cog.service = RaidService(client, repo)
    client.raids = cog.service
    import raids.service as svc
    async def ensure(g): return participant
    svc.ensure_raid_role = ensure

    check("name: nickname first", display_name(Person(1, guild, "Gala the Tank", "MrGalaxy", "mrgalaxy")) == "Gala the Tank")
    check("name: Discord display name if no nickname", display_name(Person(1, guild, None, "MrGalaxy", "mrgalaxy")) == "MrGalaxy")
    check("name: username as last resort", display_name(Person(1, guild, None, None, "mrgalaxy")) == "mrgalaxy")

    now = datetime.now(UTC)
    d = RaidDraft("Raid", "desc", None, False, False, 23 * 60, 150, 127)
    s, e = occurrence_at(d.start_minute, d.duration_minutes, d.weekdays, "Europe/Copenhagen", now)
    eid = await repo.create_event(guild_id=TEST, channel_id=CH, timezone="Europe/Copenhagen", draft=d, start=s, end=e, user_id=2)
    ev = await repo.get_event(eid); msg = await cog.service.post(ev)

    gala = Person(10, guild, "Gala the Tank", "MrGalaxy", "mrgalaxy")
    bob = Person(11, guild, None, "Bob", "bob123")
    gone = Person(12, guild, "Leaver", "Leaver", "leaver")
    for p, role in ((gala, Role.TANK), (bob, Role.DPS), (gone, Role.HEALER)):
        i = Interaction(client, p, msg); await RaidRoleButton(eid, role).callback(i); msg.embed = getattr(i, 'embed', None) or msg.embed
    names = {x.user_id: x.display_name for x in await repo.get_signups(eid, ev.cycle)}
    check("sign-up saves the server nickname", names == {10: "Gala the Tank", 11: "Bob", 12: "Leaver"}, str(names))

    # Later: Bob sets a nickname on the server, Gala removes hers, the leaver left the server
    bob._n = "Bobby (Healer main)"; gala._n = None
    fetched[11] = bob; fetched[10] = gala  # Not in the bot's member cache: looked up via the API
    await Raids._before_rollover(cog) if False else await Raids.rollover_loop._before_loop(cog)
    names = {x.user_id: x.display_name for x in await repo.get_signups(eid, ev.cycle)}
    check("startup: nickname set later is shown", names[11] == "Bobby (Healer main)", str(names))
    check("startup: removed nickname falls back to Discord name", names[10] == "MrGalaxy", str(names))
    check("startup: member who left keeps saved name", names[12] == "Leaver")
    check("startup: embed shows the new names", "Bobby" in msg.embed.fields[3].value and "MrGalaxy" in msg.embed.fields[1].value,
          str([f.value for f in msg.embed.fields]))

    # Raid start also refreshes names (member now in cache)
    guild.members[11] = bob; bob._n = "Bob the Great"
    await db.execute("UPDATE raid_events SET occurrence_start = UTC_TIMESTAMP() - INTERVAL 1 MINUTE WHERE id=%s", (eid,))
    for e2 in await repo.started_unannounced(datetime.now(UTC)):
        await cog.service.handle_start(e2, datetime.now(UTC))
    names = {x.user_id: x.display_name for x in await repo.get_signups(eid, ev.cycle)}
    check("raid start: names refreshed", names[11] == "Bob the Great" and "Bob the Great" in msg.embed.fields[3].value, str(names))
    await db.close()

import v2adapter  # noqa: E402  Reads newer-format messages like the old embed, so the checks stay the same
v2adapter.install(globals())
asyncio.run(main())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
