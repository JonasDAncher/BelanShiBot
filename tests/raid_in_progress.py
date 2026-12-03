"""Exercise the raid Options flow (skip / cancel / delete) and the uncapped tanks with fake Discord objects + real MariaDB."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import _testenv  # noqa: F401  (project on the path, test database)

import discord
from db import Database
from models import Role
from raids.entities import RaidDraft
from raids.repository import RaidRepository
from raids.schedule import UTC, occurrence_at
from raids.service import RaidService
from views.raid import RaidOptionsButton, RaidRoleButton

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


from views.raid import build_raid_layout
import v2adapter
build_raid_embed = lambda e, s: v2adapter.convert(build_raid_layout(e, s))[0]
async def main():
    db = Database(); await db.connect(); await db.init_schema()
    for t in ("raid_signups", "raid_events", "guild_settings"): await db.execute(f"DELETE FROM {t}")
    repo = RaidRepository(db); channel = FakeChannel()
    participant = FakeRole(name="RaidParticipant", id=5, mention="@RaidParticipant")
    officer = FakeRole(name="Officer", id=OFFICER_ROLE)
    guild = FakeGuild(id=G, name="Test", owner_id=1, roles=[participant, officer], members={})
    guild.get_member = lambda uid: guild.members.get(uid)
    client = SimpleNamespace(get_channel=lambda cid: channel, get_guild=lambda gid: guild)
    service = RaidService(client, repo); client.raids = service
    import raids.service as svc
    async def ensure(g): return participant
    svc.ensure_raid_role = ensure
    from raids.entities import GuildSettings
    await repo.save_settings(GuildSettings(G, OFFICER_ROLE, "Europe/Copenhagen"))
    mk = lambda uid, **kw: guild.members.setdefault(uid, FakeMember(uid, guild, **kw))
    off = mk(2, roles=[officer])

    now = datetime.now(UTC)
    from zoneinfo import ZoneInfo as _Z
    later = (now + timedelta(hours=3)).astimezone(_Z("Europe/Copenhagen"))  # Never running when the test starts
    d = RaidDraft("Mythic Test Raid", "desc", None, False, False, later.hour * 60 + later.minute, 150, 0b1111111)
    start, end = occurrence_at(d.start_minute, d.duration_minutes, d.weekdays, "Europe/Copenhagen", now)
    eid = await repo.create_event(guild_id=G, channel_id=CH, timezone="Europe/Copenhagen", draft=d, start=start, end=end, user_id=2)
    ev = await repo.get_event(eid); msg = await service.post(ev)
    await RaidRoleButton(eid, Role.DPS).callback(Interaction(client, mk(10), msg))
    ev = await repo.get_event(eid)

    e = build_raid_embed(ev, [])
    check("upcoming: normal look", not e.title.startswith("🟢") and "Repeats" in e.footer.text and "in progress" not in e.description)
    i = Interaction(client, off, msg); await RaidOptionsButton(eid).callback(i)
    labels = [c.label for c in i.shown[1].children]
    check("upcoming: menu has Skip, not End", labels == ["Edit raid", "Skip this one", "Cancel raid", "Delete raid"], str(labels))
    cancel = next(c for c in i.shown[1].children if c.label == "Cancel raid")
    check("Cancel raid button is grey (cross visible)", cancel.style is discord.ButtonStyle.secondary and cancel.emoji.name == "❌")

    # The raid starts: put its daily schedule 1 minute in the past, so the running raid is on its own schedule
    from zoneinfo import ZoneInfo
    local = (datetime.now(UTC) - timedelta(minutes=1)).astimezone(ZoneInfo("Europe/Copenhagen")).replace(second=0, microsecond=0)
    run_start = local.astimezone(UTC)
    await db.execute("UPDATE raid_events SET start_minute=%s, occurrence_start=%s, occurrence_end=%s WHERE id=%s",
                     (local.hour * 60 + local.minute, run_start.replace(tzinfo=None),
                      (run_start + timedelta(minutes=150)).replace(tzinfo=None), eid))
    sent_before = len(channel.sent)
    for ev2 in await repo.started_unannounced(datetime.now(UTC)):
        await service.handle_start(ev2, datetime.now(UTC))
    check("start: sign-up flips to in progress", msg.embed.title == "🟢 Mythic Test Raid" and "Raid in progress" in msg.embed.description
          and msg.embed.colour == discord.Colour.green() and "In progress" in msg.embed.footer.text, msg.embed.title)
    check("start: RaidParticipant pinged once", len(channel.sent) == sent_before + 1 and "starting now" in channel.sent[-1][0])
    for ev2 in await repo.started_unannounced(datetime.now(UTC)):
        await service.handle_start(ev2, datetime.now(UTC))
    check("start: handled only once", len(channel.sent) == sent_before + 1 and await repo.started_unannounced(datetime.now(UTC)) == [])

    # Click during the raid keeps the in-progress look
    ci = Interaction(client, mk(11), msg); await RaidRoleButton(eid, Role.HEALER).callback(ci)
    check("start: sign-up still possible while running", (await repo.get_signups(eid, (await repo.get_event(eid)).cycle)).__len__() == 2)

    ev = await repo.get_event(eid)
    i = Interaction(client, off, msg); await RaidOptionsButton(eid).callback(i)
    labels = [c.label for c in i.shown[1].children]
    check("running: menu has End, not Skip", labels == ["Edit raid", "End raid", "Cancel raid", "Delete raid"], str(labels))
    check("running: menu text says in progress", "in progress" in i.shown[0], i.shown[0])
    j = Interaction(client, off); await press(i.shown[1], "End raid", j)
    check("end: asks for confirmation", "post the sign-up for the next date" in j.shown[0])
    sent_before = len(channel.sent)
    k = Interaction(client, off); await press(j.shown[1], "End raid", k)
    after = await repo.get_event(eid)
    check("end: result", k.shown[0].startswith("🏁 Raid ended. Next date"), k.shown[0])
    check("end: moved to the next scheduled date (tomorrow, same time)", after.cycle == ev.cycle + 1
          and after.occurrence_start.astimezone(ZoneInfo("Europe/Copenhagen")) == local + timedelta(days=1),
          f"{after.occurrence_start} vs {local + timedelta(days=1)}")
    new_msg = channel.messages[after.message_id]
    check("end: fresh upcoming sign-up posted, old removed", msg.deleted and not new_msg.embed.title.startswith("🟢"))
    check("end: no ping/notice posted besides the sign-up", len(channel.sent) == sent_before + 1)
    check("end: sign-ups cleared and roles released", await repo.get_signups(eid, after.cycle) == []
          and participant not in guild.members[10].roles and participant not in guild.members[11].roles)
    check("end: next start not announced yet", eid not in [e.id for e in await repo.started_unannounced(datetime.now(UTC))])

    # Bot was down for the whole start: it started 1 hour ago -> embed flips, but no late ping
    await db.execute("UPDATE raid_events SET occurrence_start = UTC_TIMESTAMP() - INTERVAL 60 MINUTE, "
                     "occurrence_end = UTC_TIMESTAMP() + INTERVAL 90 MINUTE WHERE id=%s", (eid,))
    await RaidRoleButton(eid, Role.DPS).callback(Interaction(client, mk(10), new_msg))
    sent_before = len(channel.sent)
    for ev2 in await repo.started_unannounced(datetime.now(UTC)):
        await service.handle_start(ev2, datetime.now(UTC))
    check("late start: embed flips to in progress", new_msg.embed.title.startswith("🟢"))
    check("late start: no stale ping", len(channel.sent) == sent_before)

    # End raid refused when it's not running
    await db.execute("UPDATE raid_events SET occurrence_start = UTC_TIMESTAMP() + INTERVAL 60 MINUTE, "
                     "occurrence_end = UTC_TIMESTAMP() + INTERVAL 210 MINUTE WHERE id=%s", (eid,))
    from views.raid import RaidOptionsView
    msg_out = await RaidOptionsView._do_end(Interaction(client, off), await repo.get_event(eid))
    check("end: refused when not running", "isn't running" in msg_out, msg_out)
    await db.close()

import v2adapter  # noqa: E402  Reads newer-format messages like the old embed, so the checks stay the same
v2adapter.install(globals())
asyncio.run(main())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
