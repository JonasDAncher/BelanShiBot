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
        self.jump_url = f"https://discord.com/channels/1/2/{mid}"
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
        self.done = True; self.inter.shown = (content, view); self.inter.embed = embed; self.inter.ephemeral = ephemeral
    async def edit_message(self, *, content=None, view=discord.utils.MISSING, embed=discord.utils.MISSING):
        self.done = True; self.inter.shown = (content, view); self.inter.embed = embed
    async def send_modal(self, modal):
        self.done = True; self.inter.modal = modal
    async def defer(self, **_): self.done = True

class Interaction:
    def __init__(self, client, user, message=None):
        self.client, self.user, self.message, self.guild_id = client, user, message, G
        self.response, self.shown = Response(self), None
        self.followup = SimpleNamespace(send=self._followup)
    async def _followup(self, content, **_):
        self.shown = (content, None); return FakeMessage(None, 0)
    async def edit_original_response(self, *, content=None, view=None, embed=None): self.shown = (content, view); self.embed = embed

async def click(item, inter):
    await item.callback(inter)

async def press(view, label, inter):
    btn = next(c for c in view.children if getattr(c, "label", None) == label)
    await btn.callback(inter)



from cogs.raids import Raids
from views.raid_builder import RaidBuilderView
from zoneinfo import ZoneInfo
CPH = ZoneInfo("Europe/Copenhagen")

def btn(view, label_start):
    import v2adapter
    return next(c for c in v2adapter.flat(view) if c.label and c.label.startswith(label_start))

async def fill(view, user, label, *values):
    i = Interaction(None, user); await btn(view, label).callback(i)
    for item, v in zip(i.modal.inputs, values): item._value = v
    j = Interaction(None, user); await i.modal.on_submit(j)
    return j

async def main():
    db = Database(); await db.connect(); await db.init_schema()
    for t in ("raid_signups", "raid_events", "guild_settings"): await db.execute(f"DELETE FROM {t}")
    repo = RaidRepository(db); channel = FakeChannel()
    participant = FakeRole(name="RaidParticipant", id=5, mention="@RaidParticipant")
    officer_role = FakeRole(name="Officer", id=OFFICER_ROLE)
    guild = FakeGuild(id=G, name="Test", owner_id=1, roles=[participant, officer_role], members={})
    guild.get_member = lambda uid: guild.members.get(uid)
    client = SimpleNamespace(get_channel=lambda cid: channel, get_guild=lambda gid: guild, db=db)
    cog = Raids.__new__(Raids); cog.bot = client; cog.repo = repo; cog.service = RaidService(client, repo)
    client.raids = cog.service
    import raids.service as svc
    async def ensure(g): return participant
    svc.ensure_raid_role = ensure
    from raids.entities import GuildSettings
    await repo.save_settings(GuildSettings(G, OFFICER_ROLE, "Europe/Copenhagen"))
    mk = lambda uid, **kw: guild.members.setdefault(uid, FakeMember(uid, guild, **kw))
    off = mk(2, roles=[officer_role])

    # A raid on Wednesdays at 19:30, 2h30m, first raid on a fixed date 3 days from now
    now = datetime.now(UTC)
    first = (now.astimezone(CPH) + timedelta(days=3)).date()
    d = RaidDraft("Mythic Night", "Old description", 600, False, False, 19 * 60 + 30, 150, 1 << 2)
    s0 = datetime(first.year, first.month, first.day, 19, 30, tzinfo=CPH).astimezone(UTC)
    eid = await repo.create_event(guild_id=G, channel_id=CH, timezone="Europe/Copenhagen", draft=d,
                                  start=s0, end=s0 + timedelta(minutes=150), user_id=2)
    ev = await repo.get_event(eid); msg = await cog.service.post(ev)
    for uid in (10, 11): await RaidRoleButton(eid, Role.DPS).callback(Interaction(client, mk(uid), msg))

    async def open_editor():
        i = Interaction(client, off, msg); await RaidOptionsButton(eid).callback(i)
        j = Interaction(client, off); await btn(i.shown[1], "Edit raid").callback(j)
        return j.shown[1], j

    # Menu
    i = Interaction(client, off, msg); await RaidOptionsButton(eid).callback(i)
    check("menu: Edit raid is the first option", [c.label for c in i.shown[1].children][0] == "Edit raid")
    view, j = await open_editor()
    s = view.state
    check("editor: opens in the same private message, prefilled", isinstance(view, RaidBuilderView) and s.title == "Mythic Night"
          and s.description == "Old description" and s.min_item_level == 600 and s.weekdays == 1 << 2
          and s.duration_minutes == 150 and s.first_date == first and s.start_minute == 19 * 60 + 30)
    check("editor: header and Save changes enabled", "Editing raid #" in j.shown[0] and btn(view, "Save changes").disabled is False
          and btn(view, "Discard changes"))
    check("editor: preview is the sign-up box (with current sign-ups)", j.embed.title == "Mythic Night"
          and j.embed.footer.text.startswith(f"Raid #{eid}") and "Tanks" in j.embed.fields[1].name
          and "DPS (2)" in j.embed.fields[3].name, str([f.name for f in j.embed.fields]))

    # 1. Description + requirements only: date stays, sign-ups kept, sign-up message updated
    await fill(view, off, "Description", "New description **bold**")
    await fill(view, off, "Item level", "")
    await btn(view, "Enchants").callback(Interaction(None, off))
    k = Interaction(client, off); await btn(view, "Save changes").callback(k)
    ev = await repo.get_event(eid)
    check("save: result message", k.shown[0].startswith(f"✅ Raid #{eid} updated."), k.shown[0])
    check("save: fields changed", ev.description == "New description **bold**" and ev.min_item_level is None and ev.enchants_required)
    check("save: first date unchanged", ev.occurrence_start == s0)
    check("save: sign-ups kept", len(await repo.get_signups(eid, ev.cycle)) == 2)
    check("save: public sign-up updated in place", "New description" in msg.embed.description and not msg.deleted
          and "No minimum" in msg.embed.fields[0].value and "✅ Required" in msg.embed.fields[0].value.split("\n")[1])

    # 2. Repeat days changed (date untouched): next raid moves to the next day on the new schedule
    view, _ = await open_editor()
    j = await fill(view, off, "Repeats on", "Thu, Sun")
    planned = view.state.planned()[0]
    k = Interaction(client, off); await btn(view, "Save changes").callback(k)
    ev = await repo.get_event(eid)
    loc = ev.occurrence_start.astimezone(CPH)
    expect, _ = occurrence_at(19 * 60 + 30, 150, (1 << 3) | (1 << 6), "Europe/Copenhagen", datetime.now(UTC))
    check("days: next raid follows the new days", ev.weekdays == (1 << 3) | (1 << 6) and ev.occurrence_start == expect
          and loc.weekday() in (3, 6) and loc.strftime("%H:%M") == "19:30", f"{loc}")
    check("days: preview showed that same date", planned == expect)
    check("days: sign-ups kept", len(await repo.get_signups(eid, ev.cycle)) == 2)

    # 3. Explicit date and new time
    view, _ = await open_editor()
    target = (now.astimezone(CPH) + timedelta(days=5)).date()
    j = await fill(view, off, "Date & time", target.strftime("%d.%m.%Y"), "20:15")
    await fill(view, off, "Duration", "3h")
    k = Interaction(client, off); await btn(view, "Save changes").callback(k)
    ev = await repo.get_event(eid)
    check("date: moved to the chosen date and time", ev.occurrence_start == datetime(target.year, target.month, target.day, 20, 15, tzinfo=CPH).astimezone(UTC)
          and ev.duration_minutes == 180 and ev.occurrence_end - ev.occurrence_start == timedelta(hours=3) and ev.start_minute == 20 * 60 + 15)

    # 4. Running raid: extend duration, stays running and doesn't re-ping
    local = (datetime.now(UTC) - timedelta(minutes=5)).astimezone(CPH).replace(second=0, microsecond=0)
    await db.execute("UPDATE raid_events SET start_minute=%s, weekdays=127, duration_minutes=60, occurrence_start=%s, occurrence_end=%s, "
                     "reminded_cycle=cycle WHERE id=%s", (local.hour * 60 + local.minute, local.astimezone(UTC).replace(tzinfo=None),
                     (local + timedelta(minutes=60)).astimezone(UTC).replace(tzinfo=None), eid))
    view, _ = await open_editor()
    check("running: editor shows today's raid", view.state.first_date == local.date())
    await fill(view, off, "Duration", "4h")
    k = Interaction(client, off); await btn(view, "Save changes").callback(k)
    ev = await repo.get_event(eid)
    check("running: duration extended, same raid", ev.occurrence_start == local.astimezone(UTC) and ev.occurrence_end == local.astimezone(UTC) + timedelta(hours=4), k.shown[0])
    check("running: not re-announced", eid not in [e.id for e in await repo.started_unannounced(datetime.now(UTC))])
    check("running: sign-up still shows in progress", msg.embed.title.startswith("🟢"))

    # 5. Running raid moved to a future date: start is handled again then
    view, _ = await open_editor()
    tomorrow = (datetime.now(CPH) + timedelta(days=1)).date()
    await fill(view, off, "Date & time", tomorrow.strftime("%d.%m.%Y"), "19:00")
    k = Interaction(client, off); await btn(view, "Save changes").callback(k)
    row = await db.fetchone("SELECT cycle, reminded_cycle FROM raid_events WHERE id=%s", (eid,))
    check("moved later: start will be announced again", row["reminded_cycle"] < row["cycle"])
    check("moved later: sign-up no longer shows in progress", not msg.embed.title.startswith("🟢"))

    # 6. Errors
    view, _ = await open_editor()
    j = await fill(view, off, "Date & time", datetime.now(CPH).strftime("%d.%m.%Y"), (datetime.now(CPH) - timedelta(hours=5)).strftime("%H:%M"))
    check("error: raid already over refused", "already be over" in j.shown[0] or datetime.now(CPH).hour < 5, j.shown[0])
    view, _ = await open_editor()
    await fill(view, off, "Title", "Renamed")
    d2 = Interaction(None, off); await btn(view, "Discard changes").callback(d2)
    check("discard: nothing saved", d2.shown[0].startswith("Changes discarded") and (await repo.get_event(eid)).title == "Mythic Night")
    view, _ = await open_editor()
    await fill(view, off, "Title", "Gone")
    await db.execute("UPDATE raid_events SET active=0 WHERE id=%s", (eid,))
    k = Interaction(client, off); await btn(view, "Save changes").callback(k)
    check("deleted while editing: told, nothing saved", "no longer exists" in k.shown[0], k.shown[0])
    await db.execute("UPDATE raid_events SET active=1 WHERE id=%s", (eid,))

    # 7. Raid without description (made with the old form): Save disabled until it's filled in
    await db.execute("UPDATE raid_events SET description='' WHERE id=%s", (eid,))
    view, j = await open_editor()
    check("no description: Save disabled, checklist shown", btn(view, "Save changes").disabled and "⬜ Description" in j.shown[0])
    await fill(view, off, "Description", "Filled in")
    check("no description: Save enabled after filling in", not btn(view, "Save changes").disabled)

    # 8. /raid edit opens the same editor
    ci = Interaction(client, off); ci.guild = guild
    await Raids.edit.callback(cog, ci, event=eid)
    check("/raid edit: opens the editor privately", isinstance(ci.shown[1], RaidBuilderView) and ci.ephemeral and ci.shown[1].state.editing)
    ci = Interaction(client, off); await Raids.edit.callback(cog, ci, event=999999)
    check("/raid edit: unknown raid", "can't find raid" in ci.shown[0])

    # 9. Normal members still can't open the menu
    i = Interaction(client, mk(50), msg); await RaidOptionsButton(eid).callback(i)
    check("non-officer: refused", "Only officers" in i.shown[0])
    await db.close()

import v2adapter  # noqa: E402  Reads newer-format messages like the old embed, so the checks stay the same
v2adapter.install(globals())
v2adapter.install_drafts(globals())
asyncio.run(main())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
