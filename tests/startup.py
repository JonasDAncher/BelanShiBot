"""Startup without DB, admin DM, guild checks, DB watchdog, command payloads."""
import asyncio, os, sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import _testenv  # noqa: F401  (project on the path, test database)
# "nodb": the database can't be reached at startup (nothing listens on that port); "db": the test database
mode = sys.argv[1] if len(sys.argv) > 1 else "db"
if mode == "nodb":
    os.environ["DB_PORT"] = "3399"
os.environ["ADMIN_USER_ID"] = "145062634436296704"
os.environ["SYNC_COMMANDS"] = "true"  # Syncing is faked below; this test checks what would be sent

import discord
from discord.ext import tasks
tasks.Loop.start = lambda self, *a, **k: None
import admin, bot, config
results = []
def check(name, cond, detail=""): results.append((name, bool(cond), detail))


async def main():
    b = bot.BelanShiBot()
    payloads = {}
    async def fake_sync(*, guild=None):
        payloads["global" if guild is None else guild.id] = [c.to_dict(b.tree) for c in b.tree._get_all_commands(guild=guild)]
        if guild is not None and guild.id == config.SERVER_SETTINGS.servers["belan"] and mode == "nodb":
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
        return []
    b.tree.sync = fake_sync
    await b.setup_hook()
    keys_store = type(b.keys.store).__name__

    if mode == "nodb":
        check("no DB: bot still starts", True)
        check("no DB: /raid not loaded, /key from memory", b.db is None and "cogs.raids" not in b.extensions and keys_store == "MemoryKeyStore")
        check("no DB: one problem about the database", sum("couldn't use the database" in p for p in b.startup_problems) == 1, str(b.startup_problems))
        check("no DB: no noise about /raid in commands.toml", not any("/raid" in p and "commands.toml" in p for p in b.startup_problems))
        check("sync failure becomes a problem", any("Couldn't register commands" in p for p in b.startup_problems))
    else:
        check("with DB: /raid loaded, /key saved in DB", b.db is not None and "cogs.raids" in b.extensions and keys_store == "DbKeyStore")
        check("with DB: no startup problems", b.startup_problems == [], str(b.startup_problems))
        key = next(c for c in payloads["global"] if c["name"] == "key")
        opts = {o["name"]: o for o in key["options"]}
        check("/key: dungeon-name optional with autocomplete, key-level optional",
              opts["dungeon-name"].get("autocomplete") and not opts["dungeon-name"].get("required") and not opts["key-level"].get("required"), str(opts["dungeon-name"]))
        too_long = [o["name"] for c in sum(payloads.values(), []) for o in [c] + c.get("options", []) if len(o.get("description", "")) > 100]
        check("all command descriptions within Discord limits", not too_long, str(too_long))

    # Admin DM: one combined message, sent once
    sent = []
    async def fetch_user(uid):
        async def send(text): sent.append((uid, text))
        return SimpleNamespace(send=send)
    b.fetch_user = fetch_user
    b.get_user = lambda uid: None

    def role(name, assignable=True, mentionable=True):
        return SimpleNamespace(name=name, is_assignable=lambda: assignable, mentionable=mentionable)
    perms = lambda **kw: SimpleNamespace(**{**dict(manage_roles=True, mention_everyone=False, view_channel=True, send_messages=True, embed_links=True), **kw})
    good = SimpleNamespace(id=1, name="Fine server", me=SimpleNamespace(guild_permissions=perms()),
                           roles=[role("Tank"), role("Healer"), role("DPS")], get_channel=lambda cid: None)
    chan = SimpleNamespace(mention="#keys", permissions_for=lambda me: perms(send_messages=False))
    bad = SimpleNamespace(id=489890364090744892, name="Testytesti", me=SimpleNamespace(guild_permissions=perms()),
                          roles=[role("Tank", assignable=False), role("Healer", mentionable=False), role("DPS"),
                                 role("RaidParticipant", assignable=False)],
                          get_channel=lambda cid: chan)
    noroles = SimpleNamespace(id=3, name="No perms", me=SimpleNamespace(guild_permissions=perms(manage_roles=False)),
                              roles=[], get_channel=lambda cid: None)
    b._connection._guilds = {}
    type(b).guilds = property(lambda s: [good, bad, noroles])
    b._ready_once = False
    b._connection.user = SimpleNamespace(id=99)
    type(b).user = property(lambda s: SimpleNamespace(id=99, __str__=lambda: "bot"))
    await b.on_ready(); await b.on_ready()  # second on_ready (reconnect) must not DM again
    check("admin DM sent once, to the admin", len(sent) == 1 and sent[0][0] == 145062634436296704, str(len(sent)))
    text = sent[0][1] if sent else ""
    check("DM: Tank above bot role", "`Tank` role is above my own role" in text)
    check("DM: Healer not mentionable", "`Healer` isn't mentionable" in text)
    check("DM: key channel missing Send Messages", "missing Send Messages" in text)
    check("DM: missing Manage Roles", "**No perms**" in text and "Manage Roles" in text)
    check("DM: fine server not mentioned", "Fine server" not in text)
    if mode == "db":
        check("DM: RaidParticipant above bot role", "`RaidParticipant` is above my own role" in text)
    else:
        check("DM: database problem included", "couldn't use the database" in text)
    print("----- DM text -----\n" + text + "\n-------------------")

    if b.db is not None:
        await b.db.close()


async def watchdog():
    """Database unusable for 30 minutes -> one DM, only once."""
    sent = []
    async def fetch_user(uid):
        async def send(text): sent.append(text)
        return SimpleNamespace(send=send)
    fake_bot = SimpleNamespace(get_user=lambda uid: None, fetch_user=fetch_user, is_closed=lambda: len(ticks) >= 80)
    async def ready(): return None
    fake_bot.wait_until_ready = ready
    ticks = []
    class FailingDb:
        async def fetchone(self, *a):
            ticks.append(1); raise ConnectionRefusedError("refused")
    clock = [datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)]
    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None): return clock[0]
    admin.datetime = FakeDT
    real_sleep = asyncio.sleep
    async def fast_sleep(s): clock[0] += timedelta(seconds=s); await real_sleep(0)
    admin.asyncio.sleep = fast_sleep
    await admin.watch_database(fake_bot, FailingDb())
    admin.asyncio.sleep = real_sleep
    check("watchdog: one DM after 30 minutes of failures (80 checks = 80 min)", len(sent) == 1 and "unusable since" in sent[0], str(sent))
    # recovers quickly: no DM
    sent.clear(); ticks.clear(); n = [0]
    class Flaky:
        async def fetchone(self, *a):
            ticks.append(1); n[0] += 1
            if n[0] % 10: raise ConnectionRefusedError("x")  # fails 9 of 10 checks, but recovers every 10 min
    admin.asyncio.sleep = fast_sleep
    await admin.watch_database(fake_bot, Flaky())
    admin.asyncio.sleep = real_sleep
    check("watchdog: short outages don't DM", sent == [], str(sent))


asyncio.run(main())
if sys.argv[1] == "db":
    asyncio.run(watchdog())
for name, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {name}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
