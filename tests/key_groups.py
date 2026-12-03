"""End-to-end /key tests with fake Discord objects (newer message format): DB store and memory store."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import _testenv  # noqa: F401  (project on the path, test database)

import discord
import cogs.keys as keys_cog
from cogs.keys import Keys, dungeon_choices
from db import Database
from keygroups.service import KeyService
from keygroups.store import DbKeyStore, MemoryKeyStore
from models import Role
from views.key_signup import FlexOffButton, FlexOffView

UTC = timezone.utc
G, CH = 489890364090744892, 786705743336046593  # test server + its key channel (KEY_CHANNEL_RULES)
results = []
def check(name, cond, detail=""): results.append((name, bool(cond), detail))


class FakeMessage:
    def __init__(self, channel, mid, content=None, embed=None, view=None):
        self.channel, self.id, self.content, self.embed, self.view = channel, mid, content, embed, view
        self.deleted = False
        self.created_at = discord.utils.utcnow()
        self.jump_url = f"https://discord.com/channels/{G}/{CH}/{mid}"
        self.flags = SimpleNamespace(components_v2=isinstance(view, _ui.LayoutView))
    async def edit(self, *, embed=discord.utils.MISSING, view=discord.utils.MISSING, content=discord.utils.MISSING):
        if embed is not discord.utils.MISSING: self.embed = embed
        if view is not discord.utils.MISSING: self.view = view
    async def delete(self, delay=None): self.deleted = True


class FakeChannel:
    def __init__(self): self.messages, self.next_id = {}, 5000
    def new(self, **kw):
        self.next_id += 1; m = FakeMessage(self, self.next_id, **kw); self.messages[m.id] = m; return m
    def get_partial_message(self, mid):
        if mid not in self.messages or self.messages[mid].deleted:
            async def gone(*a, **k): raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "Unknown Message")
            return SimpleNamespace(edit=gone, delete=gone)
        return self.messages[mid]


class Person(SimpleNamespace):
    pass


def person(uid, name=None):
    return Person(id=uid, nick=None, global_name=name or f"P{uid}", name=f"user{uid}", mention=f"<@{uid}>",
                  display_name=name or f"P{uid}")


class Interaction:
    """Records what the bot answers. `message` is the message the clicked button is on."""
    def __init__(self, client, user, message=None, channel=None):
        self.client, self.user, self.message, self.channel = client, user, message, channel
        self.guild_id, self.channel_id = G, CH
        self.guild = SimpleNamespace(name="Testytesti", id=G)
        self.answers, self.ephemeral_views, self.deleted_original, self._done = [], [], False, False
        self.edited = None
        outer = self
        class Resp:
            def is_done(s): return outer._done
            async def send_message(s, content=None, *, embed=None, view=None, ephemeral=False, delete_after=None, **_):
                outer._done = True
                outer.answers.append(("send", content, ephemeral))
                if ephemeral:
                    outer.ephemeral_views.append(view)
                else:
                    outer.sent = outer.channel.new(content=content, embed=embed, view=view)
            async def edit_message(s, *, embed=discord.utils.MISSING, view=discord.utils.MISSING, content=None):
                outer._done = True
                outer.answers.append(("edit", content, None))
                if outer.message is not None:
                    await outer.message.edit(embed=embed, view=view)
            async def defer(s, **_): outer._done = True
        self.response = Resp()
        async def followup_send(content, *, ephemeral=False, wait=False, **_):
            outer.answers.append(("followup", content, ephemeral))
            if ephemeral:
                return FakeMessage(None, 0)
            return outer.channel.new(content=content)
        self.followup = SimpleNamespace(send=followup_send)
    async def original_response(self): return self.sent
    async def delete_original_response(self): self.deleted_original = True
    def texts(self): return [a[1] or "" for a in self.answers]


async def click(client, user, message, action):
    btns = [b for b, _ in _buttons(message)]
    gid = int(btns[0].custom_id.split(":")[1])
    inter = Interaction(client, user, message, message.channel)
    item = next(c for c in btns if c.custom_id == f"key:{gid}:{action}")
    await item.callback(inter)
    return inter


from discord import ui as _ui
def _buttons(msg):
    rows = [c for c in msg.view.children if isinstance(c, _ui.ActionRow)] if msg.view else []
    return [(b, r) for r, row in enumerate(rows) for b in row.children]
def labels(msg):
    out = [(b.item.label, r, b.item.disabled) for b, r in _buttons(msg)]
    return out or None
def _texts(msg):
    out = []
    for c in msg.view.children:
        if isinstance(c, _ui.TextDisplay): out.append(c.content)
        if isinstance(c, _ui.Container): out += [x.content for x in c.children if isinstance(x, _ui.TextDisplay)]
    return out
def _desc(msg):
    return "\n".join(_texts(msg)[1:])


def fields(msg):
    """Sections of the embed text under each '## **NAME**' heading."""
    out, current = {}, None
    for line in _desc(msg).split("\n"):
        if line.startswith("## **") and line.endswith("**"):
            current = line[5:-2]; out[current] = []
        elif current and (line.startswith("─") or line.startswith("♾️ Flex:")):
            current = None
        elif current and line:
            out[current].append(line)
        elif current and not line:
            current = None
    return {k: "\n".join(v) for k, v in out.items()}

def title(msg):
    return _texts(msg)[1].split("\n")[0]
def content(msg):
    return _texts(msg)[0]


async def run(store_kind):
    tag = f"[{store_kind}] "
    channel = FakeChannel()
    dms = []
    async def fetch_user(uid):
        async def send(text): dms.append((uid, text))
        return SimpleNamespace(id=uid, send=send)
    db = None
    if store_kind == "db":
        db = Database(); await db.connect(); await db.init_schema()
        for t in ("key_flex", "key_signups", "key_groups"): await db.execute(f"DELETE FROM {t}")
    client = SimpleNamespace(get_channel=lambda cid: channel, get_user=lambda uid: None, fetch_user=fetch_user, db=db)
    cog = Keys(client)
    client.keys = cog.service
    roles = {n: SimpleNamespace(mention=f"@{n}") for n in ("Tank", "Healer", "DPS")}
    async def ensure_roles(guild): return roles
    keys_cog.ensure_roles = ensure_roles

    creator = person(1, "Gala")
    async def new_key(**kw):
        i = Interaction(client, creator, channel=channel)
        await Keys.key.callback(cog, i, **kw)
        return i.sent

    # ---- Posting
    msg = await new_key()
    check(tag + "posted in the newer format, no embed", isinstance(msg.view, _ui.LayoutView) and msg.embed is None)
    check(tag + "no dungeon/level = any, made obvious", "**any dungeon** +any" in content(msg) and
          title(msg) == "# Gala wants to run any dungeon +any!", content(msg))
    check(tag + "button rows", labels(msg) == [("TANK", 0, False), ("HEALER", 0, False), ("DPS", 0, False), ("FLEX", 0, False),
                                               ("CANCEL", 1, False), ("LOCK RUN", 1, False)], str(labels(msg)))
    msg2 = await new_key(dungeon_name="Deadmines", key_level=12, tank=0, dps=2, time="20:00")
    check(tag + "free-text dungeon, reserved roles", title(msg2) == "# Gala wants to run a Deadmines +12 at 20:00!"
          and "❌ *Reserved*" in fields(msg2)["TANK"] and labels(msg2)[0][2] is True, title(msg2))
    check(tag + "ping line unchanged", content(msg2).endswith("They need @Healer 2 x @DPS"), content(msg2))

    # ---- Flex flow
    a, b, c, d, e, f = (person(i) for i in range(10, 16))
    fi = await click(client, a, msg, "flex")
    check(tag + "flex on: short private message with Disable flex", fi.answers[0][2] is True
          and fi.answers[0][1] == "♾️ **Flex mode is on** for Gala wants to run any dungeon +any!\n-# Press **Disable flex** (or ♾️ FLEX again) to stop."
          and isinstance(fi.ephemeral_views[0], FlexOffView))
    await click(client, a, msg, "tank"); await click(client, a, msg, "healer"); await click(client, a, msg, "dps")
    fl = fields(msg)
    check(tag + "flex player shown as Flex in every role", fl["TANK"] == "♾️ *P10* ***(Flex)***" and fl["HEALER"] == "♾️ *P10* ***(Flex)***"
          and "♾️ # 1: *P10* ***(Flex)***" in fl["DPS"], str(fl))
    await click(client, b, msg, "tank")  # regular takes tank from flexer
    fl = fields(msg)
    check(tag + "regular takes a Flex spot", fl["TANK"] == "❌ P11" and "*P10* ***(Flex)***" in fl["HEALER"])
    await click(client, c, msg, "healer")  # takes healer -> a left with only DPS -> regular
    fl = fields(msg)
    check(tag + "flexer with one role left becomes regular", fl["HEALER"] == "❌ P12" and "❌ # 1: P10" in fl["DPS"], str(fl))
    i = await click(client, d, msg, "tank")
    check(tag + "single-role holder can't be bumped", "Tank spot taken" in i.texts()[0] and fields(msg)["TANK"] == "❌ P11")

    # Disable flex from the private message: flex off + message removed
    gid = int(_buttons(msg)[0][0].custom_id.split(":")[1])
    off = Interaction(client, a, None, channel)
    await FlexOffButton(gid).callback(off)
    group = await cog.service.store.get(gid)
    check(tag + "Disable flex turns it off and removes the private message", a.id not in group.flex_users and off.deleted_original)

    # Flex off via main button within 15 min removes the private message too
    fi = await click(client, e, msg, "flex")
    fo = await click(client, e, msg, "flex")
    check(tag + "FLEX again turns it off, private message removed", fi.deleted_original and "Flex mode off" in fo.texts()[0], str(fo.texts()))

    # Group full DM: 5 distinct people, group older than 10 minutes
    msg.created_at = discord.utils.utcnow() - timedelta(minutes=11)
    await click(client, d, msg, "dps"); await click(client, e, msg, "dps")
    check(tag + "group full -> creator DM", dms and dms[-1][0] == creator.id and "has been filled" in dms[-1][1], str(dms))

    # ---- Lock
    msg3 = await new_key(dungeon_name="Iron Docks", key_level=10)
    await click(client, f, msg3, "flex"); await click(client, f, msg3, "tank"); await click(client, f, msg3, "dps")
    i = await click(client, b, msg3, "lock")
    check(tag + "only creator can lock", "did not start" in i.texts()[0])
    li = await click(client, creator, msg3, "lock")
    lock_msgs = [m for m in channel.messages.values() if (m.content or "").startswith("Run locked!")]
    check(tag + "locked: role buttons and FLEX greyed out, UN-LOCK shown",
          [x[2] for x in labels(msg3)[:4]] == [True] * 4 and labels(msg3)[5][0] == "UN-LOCK")
    check(tag + "lock message lists Flex player", lock_msgs and "<@15> *(Flex)*" in lock_msgs[-1].content, lock_msgs and lock_msgs[-1].content)
    gid3 = int(_buttons(msg3)[0][0].custom_id.split(":")[1])
    r = await cog.service.role_click(Interaction(client, b, msg3, channel), gid3, Role.DPS)
    check(tag + "locked run refuses sign-ups", (await cog.service.store.get(gid3)).holders(Role.DPS)[0].user_id == f.id
          and len((await cog.service.store.get(gid3)).holders(Role.DPS)) == 1)
    await click(client, creator, msg3, "lock")
    check(tag + "unlock removes lock message, buttons back", lock_msgs[-1].deleted and labels(msg3)[0][2] is False)

    # ---- Concurrency: 8 regular DPS clicks at once with 2 flexers holding DPS
    msg4 = await new_key(dungeon_name="The Stonecore", key_level=15)
    x1, x2 = person(30), person(31)
    for x, other in ((x1, "tank"), (x2, "healer")):
        await click(client, x, msg4, "flex"); await click(client, x, msg4, other); await click(client, x, msg4, "dps")
    racers = [person(40 + k) for k in range(8)]
    await asyncio.gather(*(click(client, r_, msg4, "dps") for r_ in racers))
    g4 = await cog.service.store.get(int(_buttons(msg4)[0][0].custom_id.split(":")[1]))
    dps_ids = [s.user_id for s in g4.holders(Role.DPS)]
    check(tag + "concurrent clicks: exactly 3 DPS, flexers bumped, nobody lost", len(dps_ids) == 3 and 30 not in dps_ids and 31 not in dps_ids
          and g4.roles_of(30) == {Role.TANK} and g4.roles_of(31) == {Role.HEALER}, f"{dps_ids} {g4.roles_of(30)} {g4.roles_of(31)}")
    check(tag + "message matches stored state", fields(msg4)["DPS"].count("❌") == 3 and "Flex" not in fields(msg4)["DPS"])

    # ---- Restart: a new service on the same storage keeps working (DB) / says gone (memory)
    msg5 = await new_key(dungeon_name="Sanguine Depths", key_level=8)
    await click(client, a, msg5, "flex"); await click(client, a, msg5, "tank"); await click(client, a, msg5, "healer")
    gid5 = int(_buttons(msg5)[0][0].custom_id.split(":")[1])
    new_store = DbKeyStore(db) if store_kind == "db" else MemoryKeyStore()
    client.keys = KeyService(client, new_store)
    i = await click(client, b, msg5, "tank")
    if store_kind == "db":
        g5 = await new_store.get(gid5)
        check(tag + "after restart: group intact, flex mode kept, click works",
              g5.roles_of(b.id) == {Role.TANK} and g5.roles_of(a.id) == {Role.HEALER} and a.id in g5.flex_users)
    else:
        check(tag + "after restart without DB: 'no longer active' (newer format keeps its look)", labels(msg5) is not None
              and any("no longer active" in t for t in i.texts()), str(i.texts()))
    client.keys = cog.service  # back to the original

    # ---- Groups posted as embeds before the switch are retired at startup (buttons removed, data dropped)
    msg_old = await new_key(dungeon_name="Iron Docks", key_level=3)
    gid_old = int(_buttons(msg_old)[0][0].custom_id.split(":")[1])
    old = await cog.service.store.get(gid_old)
    old.layout_v2 = False
    if store_kind == "db":
        await db.execute("UPDATE key_groups SET layout_v2 = 0 WHERE id = %s", (gid_old,))
    else:
        await cog.service.store.save(old); cog.service.store._groups[gid_old].layout_v2 = False
    await cog.service.retire_old_format()
    check(tag + "old-format group retired at startup", msg_old.view is None and await cog.service.store.get(gid_old) is None)
    check(tag + "new-format groups untouched by that", labels(msg) is not None or await cog.service.store.get(gid) is not None)

    # ---- Cancel
    msg6 = await new_key(dungeon_name="The Underrot", key_level=5)
    gid6 = int(_buttons(msg6)[0][0].custom_id.split(":")[1])
    i = await click(client, b, msg6, "cancel")
    check(tag + "only creator can cancel", not msg6.deleted and "did not start" in i.texts()[0])
    await click(client, creator, msg6, "cancel")
    check(tag + "cancel deletes message and group", msg6.deleted and await cog.service.store.get(gid6) is None)

    # ---- Housekeeping: lock messages after their lifetime, groups after 12 h
    msg7 = await new_key(dungeon_name="Maisara Caverns", key_level=11)
    gid7 = int(_buttons(msg7)[0][0].custom_id.split(":")[1])
    await click(client, creator, msg7, "lock")
    lm = [m for m in channel.messages.values() if (m.content or "").startswith("Run locked!")][-1]
    await cog.service.housekeeping(datetime.now(UTC) + timedelta(hours=4))
    check(tag + "old lock message deleted, group kept", lm.deleted and await cog.service.store.get(gid7) is not None)
    still = msg  # first group, made "now"
    await cog.service.housekeeping(datetime.now(UTC) + timedelta(hours=12, minutes=1))
    check(tag + "after 12 h: all buttons removed silently, text kept", labels(msg7) is None and title(msg7).startswith("# Gala wants")
          and labels(still) is None and not msg7.deleted)
    check(tag + "after 12 h: groups gone from storage", await cog.service.store.get(gid7) is None and await cog.service.store.get(gid) is None)
    if db is not None:
        n = await db.fetchone("SELECT COUNT(*) n FROM key_groups"); s = await db.fetchone("SELECT COUNT(*) n FROM key_signups")
        check(tag + "after 12 h: no rows left behind", n["n"] == 0 and s["n"] == 0, f"{n} {s}")
        await db.close()


async def main():
    check("autocomplete: empty shows all 8", len(dungeon_choices("")) == 8)
    check("autocomplete: alias 'sd'", [c.name for c in dungeon_choices("sd")][-1] == "Sanguine Depths", str([c.name for c in dungeon_choices("sd")]))
    check("autocomplete: alias 'uld'", any(c.value == "Uldaman: Legacy of Tyr" for c in dungeon_choices("uld")))
    ch = dungeon_choices("deadmines")
    check("autocomplete: free text offered as-is", ch[0].value == "deadmines" and ch[0].name == 'Use "deadmines"', str(ch))
    check("autocomplete: exact match not duplicated", [c.value for c in dungeon_choices("iron docks")] == ["Iron Docks"])
    await run("db")
    await run("memory")


asyncio.run(main())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
