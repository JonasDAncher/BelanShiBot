import _testenv  # noqa: F401  (project on the path, test database)
from datetime import datetime, timedelta, timezone
from models import KeyGroup, Role, ClickResult as R
results = []
def check(n, c, d=""): results.append((n, bool(c), d))
t0 = datetime(2026, 12, 2, tzinfo=timezone.utc)
clock = [t0]
def now():
    clock[0] += timedelta(seconds=1); return clock[0]
def new(tank=1, healer=1, dps=3):
    return KeyGroup.create(guild_id=1, channel_id=2, creator_id=1, creator_name="Creator", dungeon_name=None,
                           key_level=None, time=None, tank=tank, healer=healer, dps=dps, now=t0)
def click(g, uid, role): return g.click(uid, f"u{uid}", role, now())
def state(g): return {r.name: [s.user_id for s in g.holders(r)] for r in Role}

g = new()
check("any dungeon/level label", g.label == "any dungeon +any", g.label)
g2 = KeyGroup.create(guild_id=1, channel_id=2, creator_id=1, creator_name="c", dungeon_name="  ", key_level=12, time="20:00",
                     tank=1, healer=1, dps=3, now=t0)
check("blank dungeon = any", g2.any_dungeon and g2.label == "any dungeon +12 at 20:00", g2.label)
g3 = KeyGroup.create(guild_id=1, channel_id=2, creator_id=1, creator_name="c", dungeon_name="Deadmines", key_level=150, time=None,
                     tank=1, healer=1, dps=3, now=t0)
check("free text dungeon kept, 150 = any", g3.label == "Deadmines +any", g3.label)

# Regular basics (unchanged behaviour)
check("join", click(g, 10, Role.TANK).result is R.JOINED)
check("second tank full", click(g, 11, Role.TANK).result is R.FULL)
check("swap", click(g, 10, Role.HEALER).result is R.SWAPPED and state(g)["TANK"] == [] and state(g)["HEALER"] == [10])
check("click own role leaves", click(g, 10, Role.HEALER).result is R.LEFT and g.signups == [])

# Flex mode
g = new()
check("flex on", g.toggle_flex(20) is True)
check("flex first role = joined", click(g, 20, Role.TANK).result is R.JOINED and not g.is_flex(20))
check("flex add second", click(g, 20, Role.HEALER).result is R.FLEX_ADDED and g.is_flex(20))
check("flex add dps", click(g, 20, Role.DPS).result is R.FLEX_ADDED and g.roles_of(20) == {Role.TANK, Role.HEALER, Role.DPS})
check("flex click held role removes it", click(g, 20, Role.DPS).result is R.FLEX_REMOVED and g.roles_of(20) == {Role.TANK, Role.HEALER})
# Regular takes tank from flexer -> flexer left with healer only = regular
out = click(g, 30, Role.TANK)
check("regular takes flex spot", out.result is R.JOINED and out.bumped == 20 and state(g)["TANK"] == [30])
check("flexer left with one role is regular", g.roles_of(20) == {Role.HEALER} and not g.is_flex(20))
check("single-role holder can't be bumped", click(g, 31, Role.HEALER).result is R.FULL and state(g)["HEALER"] == [20])

# Flex can't take spots, even from other flexers
g = new(dps=1)  # 2 dps reserved -> 1 dps slot
g.toggle_flex(40); click(g, 40, Role.DPS); click(g, 40, Role.HEALER)
g.toggle_flex(41)
check("flex can't take a flex spot", click(g, 41, Role.DPS).result is R.FULL)
check("flex can't add reserved role", new(tank=0).click(5, "x", Role.TANK, now()).result is R.RESERVED)

# DPS: last flexer to join DPS is bumped first
g = new()
click(g, 50, Role.DPS)                            # regular
g.toggle_flex(51); click(g, 51, Role.TANK); click(g, 51, Role.DPS)    # flex tank+dps (dps at t)
g.toggle_flex(52); click(g, 52, Role.HEALER); click(g, 52, Role.DPS)  # flex healer+dps (dps later)
check("dps full", g.is_full(Role.DPS))
out = click(g, 53, Role.DPS)
check("last flexer in DPS bumped first", out.bumped == 52 and g.roles_of(52) == {Role.HEALER} and g.roles_of(51) == {Role.TANK, Role.DPS})
out = click(g, 54, Role.DPS)
check("then the next flexer", out.bumped == 51 and g.roles_of(51) == {Role.TANK})
check("then dps truly full", click(g, 55, Role.DPS).result is R.FULL)
check("group full = 5 distinct", g.is_group_full(), str(state(g)))

# Group full needs distinct people
g = new()
g.toggle_flex(60); click(g, 60, Role.TANK); click(g, 60, Role.HEALER)
for u in (61, 62, 63): click(g, u, Role.DPS)
check("all slots filled but flexer in two = not full", len(g.signups) == 5 and not g.is_group_full())
click(g, 64, Role.HEALER)
check("regular healer joins -> full", g.is_group_full() and g.roles_of(60) == {Role.TANK})

# F3: regular -> flex mode keeps existing role
g = new()
click(g, 70, Role.TANK)
g.toggle_flex(70); out = click(g, 70, Role.HEALER)
check("regular then flex keeps tank", out.result is R.FLEX_ADDED and g.roles_of(70) == {Role.TANK, Role.HEALER})
# Flex off + press role -> regular in that role only
g.toggle_flex(70); out = click(g, 70, Role.HEALER)
check("flex off + role = regular, others dropped", out.result is R.SWAPPED and g.roles_of(70) == {Role.HEALER})
# Flex off + press role you don't hold while flexed in others
g.toggle_flex(70); click(g, 70, Role.TANK); g.toggle_flex(70)
out = click(g, 70, Role.DPS)
check("flex off + new role = regular, flex roles dropped", g.roles_of(70) == {Role.DPS} and out.result is R.SWAPPED)
# Flex off + press role full -> nothing changes
g = new(dps=1)
click(g, 80, Role.DPS); g.toggle_flex(81); click(g, 81, Role.TANK); click(g, 81, Role.HEALER); g.toggle_flex(81)
before = list(g.signups)
check("regular into full role (no flexer) = FULL, own roles kept", click(g, 81, Role.DPS).result is R.FULL and g.signups == before)

# Locked
g = new(); g.locked = True
check("locked refuses", click(g, 90, Role.DPS).result is R.LOCKED and g.signups == [])
# Names updated on click
g = new(); g.click(95, "Old", Role.DPS, now()); g.toggle_flex(95); g.click(95, "New", Role.TANK, now())
check("names updated", all(s.name == "New" for s in g.signups))

for n, ok, d in results: print(f"{'PASS' if ok else 'FAIL'}  {n}  {'' if ok else d}")
print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} passed")
