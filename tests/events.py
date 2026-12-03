"""/event: who can create events (/event config), the builder, sign-ups, the organiser menu, start ping, end, cancel, delete."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import _testenv  # noqa: F401  (project on the path, test database)

import discord
from db import Database

G, CH = 1234, 55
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



from cogs.events import Events
from events.entities import Attendance, EventStatus
from events.permissions import NotEventCreator
from views.event import EventOptionsButton, EventOptionsView, EventSignupButton
from views.event_builder import EventBuilderView
from zoneinfo import ZoneInfo

UTC = ZoneInfo("UTC")
CPH = ZoneInfo("Europe/Copenhagen")


def btn(view, label_start):
    import v2adapter
    return next(c for c in v2adapter.flat(view) if c.label and c.label.startswith(label_start))


async def fill(view, user, label, *values):
    i = Interaction(None, user); await btn(view, label).callback(i)
    for item, v in zip(i.modal.inputs, values): item._value = v
    j = Interaction(None, user); await i.modal.on_submit(j)
    return j


async def allowed(cog, member):
    """Run /event create's permission check for this member."""
    try:
        return await Events.create.checks[0](Interaction(cog.bot, member))
    except NotEventCreator:
        return False


async def main():
    db = Database(); await db.connect(); await db.init_schema()
    for t in ("event_signups", "events", "event_settings", "guild_settings"): await db.execute(f"DELETE FROM {t}")
    channel = FakeChannel()
    roles = []
    async def create_role(name, **kw):
        r = FakeRole(name=name, id=7000 + len(roles), mention=f"@{name}"); roles.append(r); return r
    guild = FakeGuild(id=G, name="Test", owner_id=1, roles=roles, members={}, create_role=create_role)
    guild.get_member = lambda uid: guild.members.get(uid)
    async def fetch_member(uid): raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "gone")
    guild.fetch_member = fetch_member
    async def ready(): return None
    client = SimpleNamespace(get_channel=lambda cid: channel, get_guild=lambda gid: guild, guilds=[guild],
                             wait_until_ready=ready)
    client.db = db
    cog = Events(client); cog.bot = client
    client.events = cog.service
    import config
    config.events_enabled_in = lambda gid: True
    mk = lambda uid, **kw: guild.members.setdefault(uid, FakeMember(uid, guild, **kw))

    # ---- Who can create events: admins, plus the one role set with /event config
    event_role = FakeRole(name="Raid leader", id=555, mention="<@&555>")
    other_role = FakeRole(name="Officer", id=556, mention="<@&556>")
    plain, host, admin, officer = mk(10), mk(11, roles=[event_role]), mk(12, admin=True), mk(13, roles=[other_role])
    check("no role set: only admins can create events",
          not await allowed(cog, plain) and not await allowed(cog, host) and await allowed(cog, admin))
    async def config(sub, **kw):
        ci = Interaction(client, admin); ci.guild = guild
        await sub.callback(cog, ci, **kw)
        return ci.shown[0]
    text = await config(Events.config_role, role=event_role)
    check("/event config role: that role can create events", await allowed(cog, host) and not await allowed(cog, officer)
          and "<@&555> and admins" in text, text)
    await config(Events.config_role, role=other_role)
    check("/event config role again: replaces the role", await allowed(cog, officer) and not await allowed(cog, host))
    text = await config(Events.config_clear)
    check("/event config clear (no options): only admins again", not await allowed(cog, officer) and await allowed(cog, admin)
          and "Event role removed" in text and "only admins" in text, text)
    check("/event config role: the role option is required (Discord shows the role list)",
          Events.config_role._params["role"].required and Events.config_role._params["role"].type.name == "role"
          and not Events.config_clear._params)
    check("no role is created on the server", roles == [])
    await config(Events.config_role, role=event_role)  # The host below uses this role

    # ---- Builder
    class Chan(discord.TextChannel):
        def __init__(self): pass
        id = CH; mention = f"<#{CH}>"
        def permissions_for(self, m): return SimpleNamespace(view_channel=True, send_messages=True)
    guild.me = None
    i = Interaction(client, host); i.channel = Chan(); i.guild = guild
    await Events.create.callback(cog, i)
    view = i.shown[1]
    check("create: private builder", isinstance(view, EventBuilderView) and i.ephemeral)
    check("create: Publish disabled, 3 required fields", btn(view, "Publish").disabled and i.shown[0].count("⬜") == 3, i.shown[0])
    check("create: preview is the event box", i.embed.title == "Title not set" and [f.name for f in i.embed.fields] == ["✅ Attending (0)", "❔ Tentative (0)"],
          str([f.name for f in i.embed.fields]))
    await fill(view, host, "Title", "Guild meeting")
    await fill(view, host, "Description", "Talking about next season")
    day = (datetime.now(CPH) + timedelta(days=2)).date()
    j = await fill(view, host, "Date & time", day.strftime("%d.%m"), "20:00")
    check("builder: all filled -> Publish enabled, default 2h", not btn(view, "Publish").disabled and view.state.duration_minutes == 120)
    check("builder: title button turned blue", btn(view, "Title").style is discord.ButtonStyle.primary)
    j = await fill(view, host, "Date & time", "blah", "20:00")
    check("builder: bad date refused", "Date must look like" in j.shown[0])
    await fill(view, host, "Duration", "1h30m")
    p = Interaction(client, host); p.guild_id = G
    await btn(view, "Publish").callback(p)
    check("publish: done", p.shown[0].startswith("✅ Published"), p.shown[0])
    ev = (await cog.repo.active())[0]
    msg = channel.messages[ev.message_id]
    start = datetime(day.year, day.month, day.day, 20, 0, tzinfo=CPH)
    check("publish: saved with Copenhagen time and duration", ev.start_at == start.astimezone(UTC) and ev.duration_minutes == 90
          and ev.title == "Guild meeting" and ev.channel_id == CH and ev.created_by == host.id)
    check("publish: posted in the channel, with Attending/Tentative/Options",
          [b.item.label for b in msg.view.children] == ["Attending", "Tentative", "Options"], str(msg.view and [b.item.label for b in msg.view.children]))
    check("post: title, own-time-zone timestamps, footer", msg.embed.title == "Guild meeting" and f"<t:{int(start.timestamp())}:F>" in msg.embed.description
          and msg.embed.footer.text.startswith(f"Event #{ev.id} • Hosted by member11"), msg.embed.footer.text)

    # ---- Sign-ups
    a, b, c = mk(20), mk(21), mk(22)
    async def press_(member, choice):
        inter = Interaction(client, member, msg)
        await EventSignupButton(ev.id, choice).callback(inter)
        return inter
    await press_(a, Attendance.ATTENDING); await press_(b, Attendance.TENTATIVE)
    k = await press_(c, Attendance.ATTENDING)
    check("sign-ups shown in their lists", [f.name for f in k.embed.fields] == ["✅ Attending (2)", "❔ Tentative (1)"], str([f.name for f in k.embed.fields]))
    await press_(c, Attendance.TENTATIVE)
    s = {x.user_id: x.attendance for x in await cog.repo.signups(ev.id)}
    check("switching attending -> tentative", s == {20: Attendance.ATTENDING, 21: Attendance.TENTATIVE, 22: Attendance.TENTATIVE}, str(s))
    await press_(c, Attendance.TENTATIVE)
    check("pressing your own choice removes you", 22 not in {x.user_id for x in await cog.repo.signups(ev.id)})
    crowd = [mk(100 + n) for n in range(12)]
    await asyncio.gather(*(press_(m, Attendance.ATTENDING) for m in crowd))
    check("12 people at once: all stored", sum(x.attendance is Attendance.ATTENDING for x in await cog.repo.signups(ev.id)) == 13)

    # ---- Options: creator and admins only
    o = Interaction(client, a, msg); await EventOptionsButton(ev.id).callback(o)
    check("options: others refused", "Only the event's creator and admins" in o.shown[0])
    o = Interaction(client, admin, msg); await EventOptionsButton(ev.id).callback(o)
    check("options: admin gets the menu", isinstance(o.shown[1], EventOptionsView))
    o = Interaction(client, host, msg); await EventOptionsButton(ev.id).callback(o)
    menu = o.shown[1]
    check("options: creator gets Edit/Cancel/Delete", [x.label for x in menu.children] == ["Edit event", "Cancel event", "Delete event"])
    e1 = Interaction(client, host); await btn(menu, "Edit event").callback(e1)
    editor = e1.shown[1]
    check("edit: editor prefilled, with current sign-ups", isinstance(editor, EditorType) and editor.state.title == "Guild meeting"
          and editor.state.day == day and editor.state.start_minute == 20 * 60 and editor.state.duration_minutes == 90
          and e1.embed.fields[0].name == "✅ Attending (13)", str(e1.embed.fields[0].name if e1.embed else None))
    await fill(editor, host, "Title", "Guild meeting (moved)")
    await fill(editor, host, "Date & time", (day + timedelta(days=1)).strftime("%d.%m"), "21:00")
    sv = Interaction(client, host); await btn(editor, "Save changes").callback(sv)
    ev = await cog.repo.get(ev.id)
    check("edit: saved, sign-ups kept, message updated", sv.shown[0].startswith(f"✅ Event #{ev.id} updated") and ev.title == "Guild meeting (moved)"
          and len(await cog.repo.signups(ev.id)) == 14 and msg.embed.title == "Guild meeting (moved)", sv.shown[0])

    # ---- Start: in progress + ping only those attending
    await db.execute("UPDATE events SET start_at = UTC_TIMESTAMP() - INTERVAL 1 MINUTE, end_at = UTC_TIMESTAMP() + INTERVAL 1 HOUR WHERE id=%s", (ev.id,))
    sent_before = len(channel.sent)
    for e in await cog.repo.started_unannounced(datetime.now(UTC)):
        await cog.service.handle_start(e, datetime.now(UTC))
    ping, mentions = channel.sent[-1]
    check("start: post shows in progress", msg.embed.title.startswith("🟢") and "Event in progress" in msg.embed.description)
    check("start: one ping, only Attending", len(channel.sent) == sent_before + 1 and "<@20>" in ping and "<@21>" not in ping
          and len(mentions.users) == 13 and mentions.roles is False, ping[:120])
    for e in await cog.repo.started_unannounced(datetime.now(UTC)):
        await cog.service.handle_start(e, datetime.now(UTC))
    check("start: handled only once", len(channel.sent) == sent_before + 1)
    k = await press_(c, Attendance.ATTENDING)
    check("sign-ups stay open while it runs", any(x.user_id == 22 for x in await cog.repo.signups(ev.id)))

    # ---- End: marked ended, buttons gone, lists kept, clicks refused
    await db.execute("UPDATE events SET end_at = UTC_TIMESTAMP() - INTERVAL 1 SECOND WHERE id=%s", (ev.id,))
    await Events.event_loop.coro(cog)
    ev = await cog.repo.get(ev.id)
    check("end: marked ended, buttons removed, lists kept", ev.status is EventStatus.ENDED and msg.view is None
          and "has ended" in msg.embed.description and msg.embed.fields[0].name == "✅ Attending (14)")
    from events.entities import SignupStatus
    r_over = await cog.repo.toggle(ev.id, ev.message_id, 20, "x", Attendance.TENTATIVE)
    check("end: sign-ups refused", r_over.status is SignupStatus.OVER
          and {x.user_id: x.attendance for x in await cog.repo.signups(ev.id)}[20] is Attendance.ATTENDING)

    # ---- Late start (bot was down): in progress, but no stale ping
    async def quick_event(title, minutes_ago):
        from events.entities import EventDraft
        now = datetime.now(UTC)
        eid = await cog.repo.create(guild_id=G, channel_id=CH, timezone="Europe/Copenhagen", user_id=host.id, creator_name="member11",
                                    draft=EventDraft(title, "x", now - timedelta(minutes=minutes_ago), now + timedelta(hours=2)))
        e = await cog.repo.get(eid); m = await cog.service.post(e)
        return await cog.repo.get(eid), m
    late, late_msg = await quick_event("Late", 60)
    await cog.repo.toggle(late.id, late.message_id, 20, "x", Attendance.ATTENDING)
    sent_before = len(channel.sent)
    for e in await cog.repo.started_unannounced(datetime.now(UTC)):
        await cog.service.handle_start(e, datetime.now(UTC))
    check("late start: in progress, no stale ping", len(channel.sent) == sent_before and late_msg.embed.title.startswith("🟢"))

    # ---- Cancel: red, no buttons, everyone signed up pinged
    o = Interaction(client, host, late_msg); await EventOptionsButton(late.id).callback(o)
    q = Interaction(client, host); await btn(o.shown[1], "Cancel event").callback(q)
    r = Interaction(client, host); await btn(q.shown[1], "Cancel event").callback(r)
    lc = await cog.repo.get(late.id)
    check("cancel: marked cancelled, buttons gone", lc.status is EventStatus.CANCELLED and late_msg.view is None
          and late_msg.embed.title.startswith("❌ CANCELLED") and r.shown[0].startswith("❌ Event"), r.shown[0])
    check("cancel: signed-up people pinged", "<@20>" in channel.sent[-1][0] and "cancelled" in channel.sent[-1][0])

    # ---- Delete
    d, d_msg = await quick_event("To delete", -60)
    o = Interaction(client, admin, d_msg); await EventOptionsButton(d.id).callback(o)
    q = Interaction(client, admin); await btn(o.shown[1], "Delete event").callback(q)
    r = Interaction(client, admin); await btn(q.shown[1], "Delete").callback(r)
    check("delete: post and data gone", d_msg.deleted and await cog.repo.get(d.id) is None)

    await db.close()


from views.event_builder import EventBuilderView as EditorType
import v2adapter  # noqa: E402  Reads newer-format messages like an embed, so checks can read title/fields/footer
v2adapter.install(globals())
v2adapter.install_drafts(globals())
asyncio.run(main())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
