"""Exercise the raid Options flow (skip / cancel / delete) and the uncapped tanks with fake Discord objects + real MariaDB."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import _testenv  # noqa: F401  (project on the path, test database)

import discord
from db import Database
from raids.repository import RaidRepository
from raids.schedule import UTC, occurrence_at
from raids.service import RaidService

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

def btn(view, label_start):
    import v2adapter
    return next(c for c in v2adapter.flat(view) if c.label and c.label.startswith(label_start))

async def fill(view, user, label, *values):
    """Click a field button, type values into the modal, submit. Returns the interaction that got the refresh."""
    i = Interaction(None, user); await btn(view, label).callback(i)
    modal = i.modal
    for item, v in zip(modal.inputs, values): item._value = v
    j = Interaction(None, user); await modal.on_submit(j)
    return j

async def main():
    db = Database(); await db.connect(); await db.init_schema()
    for t in ("raid_signups", "raid_events", "guild_settings"): await db.execute(f"DELETE FROM {t}")
    repo = RaidRepository(db); channel = FakeChannel()
    guild = FakeGuild(id=G, name="Test", owner_id=1, roles=[], members={})
    perms = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
    text_channel = discord.TextChannel.__new__(discord.TextChannel)
    object.__setattr__(text_channel, "id", CH) if False else None
    client = SimpleNamespace(get_channel=lambda cid: channel, get_guild=lambda gid: guild, db=db)
    cog = Raids.__new__(Raids); cog.bot = client; cog.repo = repo; cog.service = RaidService(client, repo)
    client.raids = cog.service
    officer = FakeMember(2, guild, admin=True)

    # /raid create with no options -> builder; with an option -> the old one-page form
    class Chan(discord.TextChannel):
        def __init__(self): pass
        id = CH; mention = f"<#{CH}>"
        def permissions_for(self, m): return perms
    guild.me = None
    inter = Interaction(client, officer); inter.channel = Chan(); inter.guild = guild
    await Raids.create.callback(cog, inter)
    view = inter.shown[1]
    check("create: no options opens a private builder", isinstance(view, RaidBuilderView) and inter.ephemeral)
    inter2 = Interaction(client, officer); inter2.channel = Chan(); inter2.guild = guild
    await Raids.create.callback(cog, inter2, min_item_level=600, enchants=True)
    v2 = inter2.shown[1]
    check("create: options pre-fill the builder (no old form)", isinstance(v2, RaidBuilderView) and getattr(inter2, "modal", None) is None
          and v2.state.min_item_level == 600 and v2.state.enchants_required and not v2.state.consumables_required)

    check("builder: Publish disabled at start", btn(view, "Publish").disabled)
    check("builder: checklist shows 4 required fields", inter.shown[0].count("⬜") == 4, inter.shown[0])

    j = await fill(view, officer, "Title", "Heroic Night")
    check("title: saved, Publish still disabled", view.state.title == "Heroic Night" and btn(view, "Publish").disabled)
    check("title: preview updated in place", j.embed.title == "Heroic Night" and j.shown[1] is view)
    j = await fill(view, officer, "Title", "")
    check("title: empty refused with message", "can't be empty" in j.shown[0] and view.state.title == "Heroic Night")
    j = await fill(view, officer, "Description", "Bring flasks")
    j = await fill(view, officer, "Date & time", "blah", "19:30")
    check("date: bad date shows error, nothing saved", "Date must look like" in j.shown[0] and view.state.first_date is None, j.shown[0])
    j = await fill(view, officer, "Date & time", "yesterday", "19:30")
    check("date: unknown word refused", "⚠️" in j.shown[0])
    today = datetime.now(ZoneInfo("Europe/Copenhagen")).date()
    past = datetime.now(ZoneInfo("Europe/Copenhagen")) - timedelta(hours=4)
    j = await fill(view, officer, "Date & time", "today", past.strftime("%H:%M"))
    check("date: raid already over refused", "already be over" in j.shown[0] or past.date() != today, j.shown[0])
    first = today + timedelta(days=3)
    j = await fill(view, officer, "Date & time", first.strftime("%d.%m"), "19:30")
    check("date: saved", view.state.first_date == first and view.state.start_minute == 19 * 60 + 30, j.shown[0])
    check("date: does not fill in Repeats on", view.state.weekdays == 0 and btn(view, "Repeats on").style is discord.ButtonStyle.secondary
          and btn(view, "Publish").disabled)
    i = Interaction(None, officer); await btn(view, "Repeats on").callback(i)
    from raids.schedule import format_days
    check("days: form suggests the first raid's weekday", i.modal.inputs[0].default == format_days(1 << first.weekday()), i.modal.inputs[0].default)
    j = await fill(view, officer, "Repeats on", "Thu, Sun")
    check("days: saved, button turns blue", view.state.weekdays == (1 << 3) | (1 << 6) and btn(view, "Repeats on").style is discord.ButtonStyle.primary)
    check("builder: all 4 required -> Publish enabled", not btn(view, "Publish").disabled and "⬜" not in j.shown[0], j.shown[0])
    check("duration: defaults to 2h 30m", view.state.duration_minutes == 150)
    j = await fill(view, officer, "Duration", "2h30m")
    j = await fill(view, officer, "Item level", "abc")
    check("ilvl: bad value refused", "Item level must be" in j.shown[0])
    j = await fill(view, officer, "Item level", "650")
    ib = btn(view, "Item level")
    check("ilvl: button turns blue and shows the value", ib.label == "Item level: 650+" and ib.style is discord.ButtonStyle.primary,
          f"{ib.label} {ib.style}")
    i = Interaction(None, officer); await btn(view, "Enchants").callback(i)
    check("enchants: toggled on", view.state.enchants_required and btn(view, "Enchants").label == "Enchants: required")
    i = Interaction(None, officer); await btn(view, "Enchants").callback(i); await btn(view, "Enchants").callback(Interaction(None, officer))
    check("enchants: toggles back and forth", view.state.enchants_required)
    check("builder: only the creator can click", not await view.interaction_check(Interaction(None, FakeMember(9, guild))))

    # Publish failure keeps the draft
    orig_post = cog.service.post
    async def failing_post(ev): raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no")
    cog.service.post = failing_post
    p = Interaction(client, officer); await btn(view, "Publish").callback(p)
    check("publish fail: draft comes back with error", p.shown[1] is view and "couldn't post" in p.shown[0], p.shown[0])
    check("publish fail: nothing saved", await repo.list_events(G) == [])
    cog.service.post = orig_post

    p = Interaction(client, officer); await btn(view, "Publish").callback(p)
    events = await repo.list_events(G)
    check("publish: draft replaced by link, no buttons", p.shown[0].startswith("✅ Published") and p.shown[1] is None, p.shown[0])
    ev = events[0] if events else None
    expect = datetime(first.year, first.month, first.day, 19, 30, tzinfo=ZoneInfo("Europe/Copenhagen"))
    check("publish: raid saved with all fields", ev and ev.title == "Heroic Night" and ev.description == "Bring flasks"
          and ev.min_item_level == 650 and ev.enchants_required and not ev.consumables_required
          and ev.duration_minutes == 150 and ev.weekdays == (1 << 3) | (1 << 6), str(ev))
    check("publish: first raid on the chosen date and time", ev and ev.occurrence_start == expect.astimezone(UTC), f"{ev and ev.occurrence_start} vs {expect}")
    msg = channel.messages.get(ev.message_id) if ev else None
    check("publish: public sign-up posted with Tanks/Healers/DPS", msg and [f.name.split(" (")[0] for f in msg.embed.fields[1:]] == ["🛡️ Tanks", "💚 Healers", "⚔️ DPS"],
          str(msg and [f.name for f in msg.embed.fields]))
    # After the first raid, it repeats on the chosen days
    nxt, _ = occurrence_at(ev.start_minute, ev.duration_minutes, ev.weekdays, ev.timezone, ev.occurrence_end)
    check("rollover: next raid is a Thu or Sun at 19:30", nxt.astimezone(ZoneInfo("Europe/Copenhagen")).weekday() in (3, 6)
          and nxt.astimezone(ZoneInfo("Europe/Copenhagen")).strftime("%H:%M") == "19:30", str(nxt))

    # Discard
    inter3 = Interaction(client, officer); inter3.channel = Chan(); inter3.guild = guild
    await Raids.create.callback(cog, inter3); v3 = inter3.shown[1]
    d = Interaction(None, officer); await btn(v3, "Discard").callback(d)
    check("discard: draft removed", d.shown == ("Draft discarded.", None) and len(await repo.list_events(G)) == 1)
    await db.close()

import v2adapter  # noqa: E402  Reads newer-format messages like the old embed, so the checks stay the same
v2adapter.install(globals())
v2adapter.install_drafts(globals())
asyncio.run(main())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
