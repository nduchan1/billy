"""Which unit is coming: the speed (and the attacker's tournament square level) that fits an attack's travel time.

The watcher knows two moments for each new attack: the last time it saw that village's full list without it
(or the village had no attacks at all), and the first time it saw it. The attack was sent in between, so its
travel time lies in a window: landing - first seen <= travel <= landing - last clear. With the distance (both
villages' coordinates), only some unit speeds and tournament square levels give a travel time in that window.

Travel time, Travian Legends (checked against the in-game travel simulator, to the second):
    the first 20 fields at the unit's speed, the rest at speed x (1 + 0.2 x TS level);
    a speed artefact multiplies the speed on the whole way. Speeds are fields per hour, times the server's troop
    speed (2 on the group's 3x servers: rams show as 8, catapults as 6 in the simulator).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

WORLD = 401  # map squares across (-200 .. 200), wrapping around at the edges
TROOP_FACTOR = 2  # the group's 3x servers: troops move twice as fast as on a 1x server
TS_LEVELS = range(0, 21)
# speed artefacts ("titan boots", checked in game 2026-12-06): the great one x1.5 (all villages), the slight
# one x2 (its village) and the unique one x2 (all villages). Tried only when nothing fits without one.
ARTEFACTS = (1.5, 2.0)
SLACK = 2  # seconds: the travel time is rounded, the moments are read to the second

# Base speeds (1x server) and the units that have them: Romans, Teutons, Gauls, Egyptians, Huns. (Spartans and
# Vikings not added yet: their speeds are to be checked in game before they are.)
UNITS: dict[int, str] = {
    3: "catapults",
    4: "rams, or a Roman/Teuton/Egyptian chief",
    5: "Gaul/Hun chiefs, settlers or Praetorians",
    6: "slow infantry (Legionnaire, Axeman, Swordsman, Ash Warden, Bowman)",
    7: "infantry (Clubswinger, Spearman, Imperian, Phalanx, Mercenary, Khopesh, Slave Militia)",
    9: "Teuton Scouts or Teutonic Knights",
    10: "heavy cavalry (Equites Caesaris, Paladin, Resheph Chariot)",
    13: "Haeduans",
    14: "Equites Imperatoris or Marauders",
    15: "Anhur Guards or Marksmen",
    16: "fast cavalry (Equites Legati, Druidrider, Steppe Rider, Sopdu Explorer)",
    17: "Pathfinders",
    19: "Theutates Thunders or Spotters",
}
SHORT = {3: "catapults", 4: "rams/chief", 5: "chief (Gaul/Hun)/settlers", 6: "slow infantry", 7: "infantry",
         9: "Teuton scouts/knights", 10: "heavy cavalry", 13: "Haeduans", 14: "Equites Imp./Marauders",
         15: "Anhur/Marksmen", 16: "fast cavalry", 17: "Pathfinders", 19: "TT/Spotters"}


def distance(ax: int, ay: int, bx: int, by: int, world: int = WORLD) -> float:
    dx = abs(ax - bx) % world
    dy = abs(ay - by) % world
    return math.hypot(min(dx, world - dx), min(dy, world - dy))


def travel(dist: float, base_speed: float, ts: int = 0, artefact: float = 1.0, factor: float = TROOP_FACTOR) -> float:
    """Travel time in seconds (unrounded)."""
    v = base_speed * factor * artefact
    if dist <= 20:
        return dist / v * 3600
    return (20 / v + (dist - 20) / (v * (1 + 0.2 * ts))) * 3600


@dataclass(frozen=True)
class Fit:
    speed: int  # base speed (1x server)
    levels: tuple[int, ...]  # the TS levels that fit
    artefact: float = 1.0


def fits(dist: float, t_min: float, t_max: float, factor: float = TROOP_FACTOR,
         levels: tuple[int, ...] | None = None) -> list[Fit]:
    """Every speed whose travel time (at some TS level) lies in [t_min, t_max]. Without an artefact first; only if
    nothing fits, with each artefact. levels: the TS levels the attacker's village may have (None = any)."""
    allowed = tuple(levels) if levels else tuple(TS_LEVELS)
    for art in (1.0, *ARTEFACTS):
        out = []
        for s in UNITS:
            ok = tuple(ts for ts in allowed if t_min - SLACK <= travel(dist, s, ts, art, factor) <= t_max + SLACK)
            if dist <= 20:  # the tournament square does nothing this close
                ok = allowed if ok else ()
            if ok:
                out.append(Fit(s, ok, art))
        if out:
            return out
    return []


def _levels(levels: tuple[int, ...]) -> str:
    if len(levels) == len(TS_LEVELS):
        return "any TS"
    runs, start, prev = [], levels[0], levels[0]
    for x in levels[1:] + (None,):
        if x is not None and x == prev + 1:
            prev = x
            continue
        runs.append(f"{start}" if start == prev else f"{start}–{prev}")
        if x is not None:
            start = prev = x
    return "TS " + ", ".join(runs)


def describe(found: list[Fit], dist: float) -> str:
    """'catapults (TS 2–4) or rams/chief (TS 0)'; the slowest first (the siege that matters)."""
    if not found:
        return "no unit speed fits (hero boots or horse? or the watcher got its send window wrong)"
    parts = []
    for f in sorted(found, key=lambda f: f.speed):
        bit = f"**{SHORT[f.speed]}**"
        if dist > 20:
            bit += f" ({_levels(f.levels)})"
        parts.append(bit)
    text = " or ".join(parts[:4]) + (f" or {len(parts) - 4} faster kinds" if len(parts) > 4 else "")
    art = found[0].artefact
    if art != 1.0:
        text += f" — only with a ×{art:g} speed artefact"
    return text


def likely_levels(history: list[tuple[int, ...]]) -> tuple[int, ...] | None:
    """The TS levels every earlier attack from that village allowed (None if they disagree or there are none)."""
    sets = [set(h) for h in history if h]
    if not sets:
        return None
    common = set.intersection(*sets)
    return tuple(sorted(common)) if common else None
