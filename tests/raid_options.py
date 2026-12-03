"""Exercise the raid Options flow (skip / cancel / delete) and the uncapped tanks with fake Discord objects + real MariaDB."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import _testenv  # noqa: F401  (project on the path, test database)

import discord
from db import Database
from models import Role
from raids.entities import RaidDraft, ToggleStatus
from raids.repository import RaidRepository
from raids.schedule import UTC, occurrence_at
from raids.service import RaidService
from views.raid import RaidOptionsButton, RaidOptionsView, RaidRoleButton, ConfirmView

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

# ---------- Test ----------
async def main():
    db = Database(); await db.connect(); await db.init_schema()
    for t in ("raid_signups", "raid_events", "guild_settings"): await db.execute(f"DELETE FROM {t}")
    repo = RaidRepository(db)
    channel = FakeChannel()
    participant = FakeRole(name="RaidParticipant", id=5, mention="@RaidParticipant")
    officer = FakeRole(name="Officer", id=OFFICER_ROLE)
    guild = FakeGuild(id=G, name="Test", owner_id=1, roles=[participant, officer], members={})
    guild.get_member = lambda uid: guild.members.get(uid)
    async def fetch_member(uid): raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "gone")
    guild.fetch_member = fetch_member
    client = SimpleNamespace(get_channel=lambda cid: channel, get_guild=lambda gid: guild)
    service = RaidService(client, repo); client.raids = service
    import utils  # noqa: F401
    async def ensure_raid_role(g): return participant
    import raids.service as svc; svc.ensure_raid_role = ensure_raid_role

    from raids.entities import GuildSettings
    await repo.save_settings(GuildSettings(G, OFFICER_ROLE, "Europe/Copenhagen"))
    mk = lambda uid, **kw: guild.members.setdefault(uid, FakeMember(uid, guild, **kw))
    officer_m = mk(2, roles=[officer]); admin_m = mk(3, admin=True); pleb = mk(4)

    async def new_raid(title):
        now = datetime.now(UTC)
        d = RaidDraft(title, "", None, False, False, 23 * 60 + 59, 60, 0b1111111)  # daily 23:59, 1h
        s, e = occurrence_at(d.start_minute, d.duration_minutes, d.weekdays, "Europe/Copenhagen", now)
        eid = await repo.create_event(guild_id=G, channel_id=CH, timezone="Europe/Copenhagen", draft=d, start=s, end=e, user_id=2)
        ev = await repo.get_event(eid); msg = await service.post(ev)
        return await repo.get_event(eid), msg

    # --- Sign-up view has the Options button; tanks are uncapped
    ev, msg = await new_raid("Raid A")
    labels = [c.item.label if hasattr(c, "item") else c.label for c in msg.view.children]
    check("view: 3 role buttons + Options", labels == ["TANK", "HEALER", "DPS", "Options"], str(labels))
    for uid in range(10, 16):
        m = mk(uid); inter = Interaction(client, m, msg)
        await click(RaidRoleButton(ev.id, Role.TANK), inter)
    signups = await repo.get_signups(ev.id, ev.cycle)
    check("tanks: 6 tanks can sign up", sum(s.role is Role.TANK for s in signups) == 6, str(len(signups)))
    from views.raid import build_raid_layout; import v2adapter; build_raid_embed = lambda e, s: v2adapter.convert(build_raid_layout(e, s))[0]; f = build_raid_embed(ev, signups).fields[1].name; check("tanks: embed header has no cap", f == "🛡️ Tanks (6)", f)
    check("tanks: sign-ups got RaidParticipant", participant in guild.members[10].roles)

    # --- Options permission
    inter = Interaction(client, pleb, msg); await click(RaidOptionsButton(ev.id), inter)
    check("options: normal member refused", "Only officers" in inter.shown[0] and inter.shown[1] is None, inter.shown[0])
    inter = Interaction(client, officer_m, msg); await click(RaidOptionsButton(ev.id), inter)
    check("options: officer gets menu", isinstance(inter.shown[1], RaidOptionsView), str(inter.shown))
    check("options: menu has 3 actions", [c.label for c in inter.shown[1].children] == ["Edit raid", "Skip this one", "Cancel raid", "Delete raid"])
    inter2 = Interaction(client, admin_m, msg); await click(RaidOptionsButton(ev.id), inter2)
    check("options: admin gets menu", isinstance(inter2.shown[1], RaidOptionsView))
    menu = inter.shown[1]
    check("options: menu locked to its user", not await menu.interaction_check(Interaction(client, admin_m)))

    # --- Back button returns to the menu without changes
    i = Interaction(client, officer_m); await press(menu, "Skip this one", i)
    confirm = i.shown[1]
    check("skip: asks for confirmation", isinstance(confirm, ConfirmView) and "move on to the next date" in i.shown[0])
    i = Interaction(client, officer_m); await press(confirm, "Back", i)
    check("back: returns to the menu", isinstance(i.shown[1], RaidOptionsView))
    check("back: nothing changed", (await repo.get_event(ev.id)).cycle == ev.cycle)

    # --- Skip
    menu = i.shown[1]
    i0 =Interaction(client, officer_m); await press(menu, "Skip this one", i0)
    i1 = Interaction(client, officer_m); await press(i0.shown[1], "Skip it", i1)
    after = await repo.get_event(ev.id)
    check("skip: result message", i1.shown[0].startswith("⏭️ Skipped"), i1.shown[0])
    check("skip: cycle advanced by one", after.cycle == ev.cycle + 1)
    check("skip: next date is one day later", after.occurrence_start == ev.occurrence_start + timedelta(days=1),
          f"{ev.occurrence_start} -> {after.occurrence_start}")
    check("skip: sign-ups cleared", await repo.get_signups(ev.id, after.cycle) == [])
    notice, am = channel.sent[-2]
    check("skip: notice pings the 6 signed-up users", notice.startswith("❌ **Raid A**") and all(f"<@{u}>" in notice for u in range(10, 16))
          and len(am.users) == 6 and am.roles is False and am.everyone is False, notice)
    check("skip: fresh sign-up posted, old removed", channel.messages[after.message_id].embed is not None and msg.deleted
          and after.message_id != msg.id)
    check("skip: RaidParticipant released", participant not in guild.members[10].roles)
    # Old menu (now stale cycle) must not skip again
    i2 = Interaction(client, officer_m); await press(menu, "Skip this one", i2)
    i3 = Interaction(client, officer_m); await press(i2.shown[1], "Skip it", i3)
    check("skip: stale menu does nothing", "moved on" in i3.shown[0] and (await repo.get_event(ev.id)).cycle == after.cycle, i3.shown[0])
    # Options on the old (deleted) message is stale
    i4 = Interaction(client, officer_m, msg); await click(RaidOptionsButton(ev.id), i4)
    check("options: old message is stale", "outdated" in i4.shown[0])

    # --- Cancel for good
    msg2 = channel.messages[after.message_id]
    await click(RaidRoleButton(ev.id, Role.DPS), Interaction(client, guild.members[10], msg2))
    i = Interaction(client, officer_m, msg2); await click(RaidOptionsButton(ev.id), i)
    j = Interaction(client, officer_m); await press(i.shown[1], "Cancel raid", j)
    k = Interaction(client, officer_m); await press(j.shown[1], "Cancel raid", k)
    check("cancel: result message", k.shown[0].startswith("❌ Raid"), k.shown[0])
    check("cancel: raid inactive and hidden from /raid list", await repo.get_event(ev.id) is None and await repo.list_events(G) == [])
    check("cancel: message marked cancelled, buttons removed",
          msg2.embed.title.startswith("❌ CANCELLED") and msg2.view is None and not msg2.deleted, msg2.embed.title)
    check("cancel: notice pings signed-up user", "<@10>" in channel.sent[-1][0] and "will not repeat" in channel.sent[-1][0])
    check("cancel: role released", participant not in guild.members[10].roles)
    due = await repo.due_events(datetime.now(UTC) + timedelta(days=3))
    check("cancel: never rolls over again", ev.id not in [e.id for e in due])
    r = await repo.toggle_signup(ev.id, msg2.id, 77, "x", Role.DPS, datetime.now(UTC))
    check("cancel: sign-ups refused", r.status is ToggleStatus.MISSING)

    # --- Delete
    ev3, msg3 = await new_raid("Raid B")
    i = Interaction(client, admin_m, msg3); await click(RaidOptionsButton(ev3.id), i)
    j = Interaction(client, admin_m); await press(i.shown[1], "Delete raid", j)
    check("delete: asks for confirmation", "Delete **Raid B**" in j.shown[0])
    k = Interaction(client, admin_m); await press(j.shown[1], "Delete", k)
    check("delete: done", k.shown[0].startswith("🗑️") and msg3.deleted and await repo.get_event(ev3.id) is None)
    n = await db.fetchone("SELECT COUNT(*) n FROM raid_events WHERE id=%s", (ev3.id,))
    check("delete: row removed (not just inactive)", n["n"] == 0)

    # --- Skip refused once the occurrence has ended
    ev4, msg4 = await new_raid("Raid C")
    await db.execute("UPDATE raid_events SET occurrence_end = UTC_TIMESTAMP() - INTERVAL 1 MINUTE WHERE id=%s", (ev4.id,))
    i = Interaction(client, officer_m, msg4); await click(RaidOptionsButton(ev4.id), i)
    j = Interaction(client, officer_m); await press(i.shown[1], "Skip this one", j)
    k = Interaction(client, officer_m); await press(j.shown[1], "Skip it", k)
    check("skip: refused after the raid ended", "already ended" in k.shown[0], k.shown[0])

    # --- /raid delete still uses the default confirm labels
    cv = ConfirmView(1, lambda i: None)
    check("confirm view defaults unchanged", [c.label for c in cv.children] == ["Delete", "Keep it"])

    await db.close()

import v2adapter  # noqa: E402  Reads newer-format messages like the old embed, so the checks stay the same
v2adapter.install(globals())
asyncio.run(main()) if True else None
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
