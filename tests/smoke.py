"""Smoke test: schedule maths, startup and command registration, and the raid repository on the test database."""
import asyncio
import sys
import traceback
from datetime import datetime, timedelta
from types import SimpleNamespace

import _testenv  # noqa: F401  (project on the path, test database)

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))


async def section(name, coro):
    try:
        await coro
    except Exception:
        results.append((f"{name}: crashed", False, traceback.format_exc()))


User = lambda i, n="user": SimpleNamespace(id=i, display_name=f"{n}{i}", name=f"{n}{i}", mention=f"<@{i}>")


# ---------------- Pure logic ----------------
async def pure_logic():
    from models import Role
    from raids.schedule import (parse_days, parse_time, parse_duration, occurrence_at, format_days,
                                format_duration, ScheduleError, UTC)
    check("days: 'Thu, Sun'", parse_days("Thu, Sun") == (1 << 3) | (1 << 6))
    check("days: wrap fri-mon", format_days(parse_days("fri-mon")) == "Mon, Fri, Sat, Sun")
    check("days: weekends", format_days(parse_days("weekends")) == "Sat, Sun")
    check("days: daily", format_days(parse_days("every day")) == "Every day")
    try:
        parse_days("funday"); check("days: bad day rejected", False)
    except ScheduleError:
        check("days: bad day rejected", True)
    check("time: 7:30pm", parse_time("7:30pm") == 19 * 60 + 30)
    check("time: 1930", parse_time("1930") == 19 * 60 + 30)
    check("time: 12am -> 0", parse_time("12am") == 0)
    check("duration: 2h30m", parse_duration("2h30m") == 150)
    check("duration: 2.5h", parse_duration("2.5h") == 150)
    check("duration: 90 (minutes)", parse_duration("90") == 90)
    check("duration: 3 (hours)", parse_duration("3") == 180)
    check("duration fmt", format_duration(150) == "2h 30m")

    # Thursday 19:30 Copenhagen, 3h. 2026-11-12 is a Thursday.
    thu = 1 << 3
    s, e = occurrence_at(19 * 60 + 30, 180, thu, "Europe/Copenhagen", datetime(2026, 11, 12, 12, tzinfo=UTC))
    check("occurrence: same-day upcoming", s == datetime(2026, 11, 12, 18, 30, tzinfo=UTC) and e - s == timedelta(hours=3))
    s2, _ = occurrence_at(19 * 60 + 30, 180, thu, "Europe/Copenhagen", datetime(2026, 11, 12, 20, tzinfo=UTC))
    check("occurrence: still current while running", s2 == s)
    s3, _ = occurrence_at(19 * 60 + 30, 180, thu, "Europe/Copenhagen", datetime(2026, 11, 12, 21, 31, tzinfo=UTC))
    check("occurrence: next week after end", s3 == s + timedelta(days=7))
    # DST: Copenhagen switches to CEST on 2027-03-28; Thu 2027-04-01 19:30 local = 17:30 UTC
    s4, _ = occurrence_at(19 * 60 + 30, 180, thu, "Europe/Copenhagen", datetime(2027, 3, 30, tzinfo=UTC))
    check("occurrence: wall-clock kept across DST", s4 == datetime(2027, 4, 1, 17, 30, tzinfo=UTC), str(s4))
    # Crossing midnight: daily 23:00 for 2h, at 00:30 local -> yesterday's occurrence is current
    s5, _ = occurrence_at(23 * 60, 120, 0b1111111, "UTC", datetime(2026, 11, 13, 0, 30, tzinfo=UTC))
    check("occurrence: crosses midnight", s5 == datetime(2026, 11, 12, 23, tzinfo=UTC))

    from raids.entities import decide_toggle, ToggleStatus
    check("raid toggle: tanks uncapped", decide_toggle(None, Role.TANK) is ToggleStatus.JOINED)
    check("raid toggle: own role leaves", decide_toggle(Role.DPS, Role.DPS) is ToggleStatus.LEFT)

    from content import QUIZ_QUESTIONS
    ok = all(0 <= q.correct < len(q.answers) for q in QUIZ_QUESTIONS) if hasattr(QUIZ_QUESTIONS[0], "correct") else True
    check(f"quiz: {len(QUIZ_QUESTIONS)} questions load", len(QUIZ_QUESTIONS) > 0 and ok)


# ---------------- Bot startup ----------------
async def bot_startup():
    import config
    importlib_reload_config(config)
    import bot as botmod
    b = botmod.BelanShiBot()
    try:
        await b.setup_hook()
        check("startup: all 6 extensions loaded",
              set(b.extensions) == {"cogs.guild_events", "cogs.keys", "cogs.roles", "cogs.quiz", "cogs.raids", "cogs.events"},
              str(list(b.extensions)))
        globals_ = {c.name for c in b.tree.get_commands()}
        guild_ = {c.name for c in b.tree.get_commands(guild=__import__("discord").Object(id=config.SERVER_SETTINGS.servers["test"]))}
        check("startup: key, roles, raid and event are global", {"key", "roles", "raid", "event"} <= globals_, str(globals_))
        check("startup: /quiz registered (guild or global)", "quiz" in globals_ | guild_, f"global={globals_} guild={guild_}")
        belan_ = {c.name for c in b.tree.get_commands(guild=__import__("discord").Object(id=config.SERVER_SETTINGS.servers["belan"]))}
        check("startup: /quiz on the test server only (hidden elsewhere)", "quiz" in guild_ and "quiz" not in belan_ and "quiz" not in globals_,
              f"global={globals_} test={guild_} belan={belan_}")
        raid = b.tree.get_command("raid")
        subs = {c.name for c in raid.commands} if raid else set()
        check("startup: /raid subcommands", subs == {"setup", "create", "edit", "delete", "repost", "list"}, str(subs))
        # Serialising every command to the payload Discord would receive catches bad names/descriptions/options
        for cmd in b.tree.get_commands() + b.tree.get_commands(guild=__import__("discord").Object(id=config.SERVER_SETTINGS.servers["test"])):
            cmd.to_dict(b.tree)
        check("startup: command payloads valid", True)
        check("startup: raid service attached", b.raids is not None)
        # Schema init is idempotent (ALTER ... IF NOT EXISTS etc.)
        await b.db.init_schema()
        check("startup: schema init re-runnable", True)
        await b.unload_extension("cogs.raids")
    finally:
        if b.db:
            await b.db.close()
        await b.http.close() if b.http._HTTPClient__session else None


def importlib_reload_config(config):
    import importlib
    importlib.reload(config)


# ---------------- Raid repository against MariaDB ----------------
async def repository():
    from db import Database
    from models import Role
    from raids.entities import RaidDraft, ToggleStatus
    from raids.repository import RaidRepository
    from raids.schedule import UTC, occurrence_at
    from views.raid import build_raid_layout
    import v2adapter
    build_raid_embed = lambda e, s: v2adapter.convert(build_raid_layout(e, s))[0]

    db = Database()
    await db.connect(); await db.init_schema()
    for t in ("raid_signups", "raid_events", "guild_settings"):
        await db.execute(f"DELETE FROM {t}")
    repo = RaidRepository(db)
    G = 1234
    try:
        st = await repo.get_settings(G)
        check("repo: default settings use DEFAULT_TIMEZONE", st.timezone == "Europe/Copenhagen", st.timezone)
        st.officer_role_id = 999; st.timezone = "Europe/London"
        await repo.save_settings(st)
        await repo.save_settings(st)  # upsert twice
        st2 = await repo.get_settings(G)
        check("repo: settings upsert", st2.officer_role_id == 999 and st2.timezone == "Europe/London")

        now = datetime.now(UTC)
        draft = RaidDraft("Liberation of Undermine", "Bring flasks", 650, True, False, 19 * 60 + 30, 180, 0b1111111)
        start, end = occurrence_at(draft.start_minute, draft.duration_minutes, draft.weekdays, "Europe/London", now)
        eid = await repo.create_event(guild_id=G, channel_id=55, timezone="Europe/London", draft=draft,
                                      start=start, end=end, user_id=1)
        await repo.set_message_id(eid, 777)
        ev = await repo.get_event(eid, G)
        check("repo: event round-trips", ev and ev.title == draft.title and ev.occurrence_start == start
              and ev.message_id == 777 and ev.enchants_required and not ev.consumables_required)
        check("repo: guild scoping", await repo.get_event(eid, 4321) is None)

        t = lambda uid, role, msg=777: repo.toggle_signup(eid, msg, uid, f"p{uid}", role, now)
        check("signup: join tank", (await t(1, Role.TANK)).status is ToggleStatus.JOINED)
        check("signup: 2nd tank", (await t(2, Role.TANK)).status is ToggleStatus.JOINED)
        check("signup: 3rd tank allowed", (await t(3, Role.TANK)).status is ToggleStatus.JOINED)
        await t(3, Role.TANK)  # leave again
        check("signup: join healer", (await t(3, Role.HEALER)).status is ToggleStatus.JOINED)
        r = await t(2, Role.DPS)
        check("signup: swap tank->dps", r.status is ToggleStatus.SWAPPED)
        check("signup: leave", (await t(3, Role.HEALER)).status is ToggleStatus.LEFT)
        check("signup: stale message", (await t(4, Role.DPS, msg=111)).status is ToggleStatus.STALE)
        # Concurrent clicks from different users all succeed and none are lost
        rs = await asyncio.gather(*(t(100 + i, Role.TANK) for i in range(5)))
        joined = sum(x.status is ToggleStatus.JOINED for x in rs)
        check("signup: concurrent clicks all stored", joined == 5, f"joined={joined}")
        signups = await repo.get_signups(eid, ev.cycle)
        check("signup: stored state", sum(s.role is Role.TANK for s in signups) == 6 and len(signups) == 7,
              str([(s.user_id, s.role.name) for s in signups]))
        check("signup: still_signed_up", await repo.still_signed_up(G, [1, 2, 3]) == {1, 2})

        emb = build_raid_embed(ev, signups)
        check("embed: raid embed builds", emb.title and len(emb.fields) > 0 and len(emb) < 6000)

        # Reminders: pretend it started 1 minute ago
        await db.execute("UPDATE raid_events SET occurrence_start=%s, occurrence_end=%s WHERE id=%s",
                         ((now - timedelta(minutes=1)).replace(tzinfo=None), (now + timedelta(hours=1)).replace(tzinfo=None), eid))
        due = await repo.started_unannounced(now)
        check("reminder: due", [e.id for e in due] == [eid])
        check("reminder: claimed once", await repo.claim_reminder(eid, ev.cycle) and not await repo.claim_reminder(eid, ev.cycle))
        check("reminder: not due after claim", await repo.started_unannounced(now) == [])

        # Rollover: make it end in the past
        await db.execute("UPDATE raid_events SET occurrence_end=%s WHERE id=%s", ((now - timedelta(seconds=1)).replace(tzinfo=None), eid))
        check("signup: ended occurrence refused", (await t(9, Role.DPS)).status is ToggleStatus.ENDED)
        due = await repo.due_events(now)
        check("rollover: due", [e.id for e in due] == [eid])
        ns, ne = start + timedelta(days=1), end + timedelta(days=1)
        rolled = await repo.roll_over(eid, ev.cycle, ns, ne)
        check("rollover: advances cycle and returns finished users",
              rolled and rolled[0].cycle == ev.cycle + 1 and len(rolled[1]) == 7, str(rolled and rolled[1]))
        check("rollover: second attempt is a no-op", await repo.roll_over(eid, ev.cycle, ns, ne) is None)
        check("rollover: sign-ups wiped", await repo.get_signups(eid, ev.cycle + 1) == [] and await repo.get_signups(eid, ev.cycle) == [])
        check("reminder: re-armed for new cycle", not (await repo.get_event(eid)).cycle == ev.cycle)

        await t(5, Role.DPS)
        check("delete: removes event", await repo.delete_event(eid, G))
        n = await db.fetchone("SELECT COUNT(*) AS n FROM raid_signups WHERE event_id=%s", (eid,))
        check("delete: sign-ups cascade", n["n"] == 0)
    finally:
        await db.close()


# ---------------- Key embed ----------------
async def key_view():
    from models import KeyGroup, Role
    from views.key_signup import KeyView, build_key_embed, build_key_content, build_lock_message
    g = KeyGroup.create(User(1), "Dawnbreaker", 8, None, tank=1, healer=0, dps=3)
    g.toggle(User(2), Role.TANK)
    emb = build_key_embed(g)
    check("key embed builds", emb.title or emb.description)
    roles = {r.value: SimpleNamespace(mention=f"@{r.value}") for r in Role}
    content = build_key_content(g, roles)
    check("key content pings only open roles", "@Healer" not in content and "@DPS" in content, content)
    view = KeyView(g)
    labels = {getattr(c, "label", None): c.disabled for c in view.children}
    check("key view: healer button disabled when reserved", labels.get("HEALER") is True, str(labels))
    check("lock message builds", isinstance(build_lock_message(g), str))


async def main():
    await section("pure logic", pure_logic())
    await section("bot startup", bot_startup())
    await section("repository", repository())
    width = max(len(n) for n, _, _ in results)
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {'' if ok else detail}")
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


asyncio.run(main())
