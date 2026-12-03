"""A raid sign-up still in the old embed format is reposted once in the newer format, then edited in place."""
import asyncio
import _testenv  # noqa: F401  (project on the path, test database)
from types import SimpleNamespace
from datetime import datetime, timezone
import discord
from discord import ui
from db import Database
from raids.repository import RaidRepository
from raids.service import RaidService
from raids.entities import RaidDraft
from raids.schedule import occurrence_at
UTC = timezone.utc
results = []
def check(n, c, d=""): results.append((n, bool(c), d))
class Msg:
    def __init__(s, ch, mid, embed=None, view=None): s.ch, s.id, s.embed, s.view, s.deleted, s.edits = ch, mid, embed, view, False, 0
    async def edit(s, **k):
        if s.embed is not None and isinstance(k.get("view"), ui.LayoutView):
            raise discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), "can't mix")
        s.view = k.get("view", s.view); s.edits += 1
    async def delete(s): s.deleted = True
class Chan:
    def __init__(s): s.m, s.n = {}, 100
    async def send(s, embed=None, view=None, **k):
        s.n += 1; s.m[s.n] = Msg(s, s.n, embed, view); return s.m[s.n]
    def get_partial_message(s, mid): return s.m[mid]
async def main():
    db = Database(); await db.connect(); await db.init_schema()
    for t in ("raid_signups", "raid_events"): await db.execute(f"DELETE FROM {t}")
    repo = RaidRepository(db); ch = Chan()
    svc = RaidService(SimpleNamespace(get_channel=lambda c: ch, get_guild=lambda g: None), repo)
    d = RaidDraft("Old raid", "x", None, False, False, 23 * 60, 150, 127)
    s, e = occurrence_at(23 * 60, 150, 127, "Europe/Copenhagen", datetime.now(UTC))
    eid = await repo.create_event(guild_id=1, channel_id=2, timezone="Europe/Copenhagen", draft=d, start=s, end=e, user_id=1)
    old = await ch.send(embed=discord.Embed(title="old embed"))
    await db.execute("UPDATE raid_events SET message_id=%s, layout_v2=0 WHERE id=%s", (old.id, eid))  # as the raid branch leaves it
    ev = await repo.get_event(eid)
    check("old sign-up is marked old format", not ev.layout_v2)
    await svc.refresh(ev)
    ev2 = await repo.get_event(eid)
    new = ch.m[ev2.message_id]
    check("refresh reposts it in the new format", ev2.message_id != old.id and isinstance(new.view, ui.LayoutView) and new.embed is None)
    check("old embed message removed", old.deleted)
    check("marked new format", ev2.layout_v2)
    n_before = len(ch.m)
    await svc.refresh(ev2)
    check("next refresh edits in place (no new post)", len(ch.m) == n_before and new.edits == 1 and (await repo.get_event(eid)).message_id == new.id)
    await db.close()
asyncio.run(main())
for n, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {n}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
