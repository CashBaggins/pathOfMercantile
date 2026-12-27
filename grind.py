"""Session activity estimates. Pure replay over the gold watcher's timestamps."""
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from itertools import groupby

HUBS = {"town", "hideout", "temple hub", "abyss hub"}
TRADE = {"merchant", "purchase", "market", "exchange"}
FARM = {"mapping", "field", "vendor", "route", "stash"}


@dataclass(frozen=True)
class Span:
    start: float
    end: float
    activity: str

    @property
    def grinding(self):
        return self.activity in FARM


@dataclass(frozen=True)
class Rates:
    seconds: float
    gold: int | None
    xp: int | None

    def hourly(self, value):
        if self.seconds >= 60 and value is not None:
            return value * 3600 / self.seconds

    @property
    def gph(self):
        return self.hourly(self.gold)

    @property
    def xph(self):
        return self.hourly(self.xp)


@dataclass(frozen=True)
class Pace:
    activity: str
    grinding: bool
    grind: Rates
    session: Rates
    seconds_by_activity: dict[str, float]
    xp_covered_seconds: float
    xp_estimated: bool
    mixed_xp: int
    last_xp: float | None
    last_gold: float | None
    visual_seconds: float
    delayed_gold: int

    @property
    def share(self):
        if self.session.seconds:
            return self.grind.seconds / self.session.seconds


def _base(s):
    if s["focus"] != "foreground":
        return "away" if s["focus"] == "background" else "unobserved"
    if s.get("wallet") in ("size", "obscured", "unknown", "waiting"):
        return "uncertain"
    if s.get("play") in ("tree", "paused"):
        return s["play"]
    if s["panel"] in TRADE:
        return "market"
    if s["panel"] == "vendor":
        return "vendor"
    if s.get("play") in ("unavailable", "still"):
        return "uncertain"
    if s["kind"] in HUBS:
        return "hub"
    if s["code"] in ("Abyss_Pinnacle", "ChayulaLeague"):
        return "field"
    if s["kind"] in ("unknown", "other area") and not s["code"].startswith("Map_"):
        return "uncertain"
    return "mapping" if s["code"].startswith("Map") else "field"


def _scan_transitions(states, scans):
    """Locate selector transitions between verified consecutive book reads.

    Reads alone are point evidence. Require the watcher to see exchange
    at both ends and continuous matching hub activity in between. Reject
    the entire pair on a break. Never extend a scan to its setup or tail.
    """
    starts = [s["a"] for s in states]
    supported = set()
    for a, b, _ in scans:
        left, right = bisect_right(starts, a) - 1, bisect_right(starts, b) - 1
        if left < 0 or right <= left or states[right]["b"] <= b:
            continue
        first = states[left]
        if (first["panel"] != "exchange" or states[right]["panel"] != "exchange"
                or first["kind"] not in HUBS or not first["code"]):
            continue
        for i in range(left, right + 1):
            s = states[i]
            if (s["focus"] != "foreground" or s.get("play") != "normal"
                    or s.get("wallet") not in ("visible", "hidden")
                    or s["kind"] != first["kind"] or s["code"] != first["code"]
                    or s.get("seed") != first.get("seed") or s.get("scene") != first.get("scene")
                    or s.get("entry") or s.get("login")
                    or (i > left and s["a"] != states[i - 1]["b"])):
                break
            if s["panel"] != "exchange" and (
                s["panel"] or s["wallet"] != "hidden" or s.get("bag") or s.get("inventory_v1")
            ):
                break
        else:
            supported.update(range(left + 1, right))
    return supported


def classify(states, changes=(), *, scans=()):
    """Partition half-open states, splitting clock boundaries even without new reads.

    Group uninterrupted ordinary hub visits. A short direct field return is
    routine. Longer visits get only the route and nearby vendor work. Never
    bridge a break in focus, explicit menu, capture gap or trading screen.
    """
    base = [_base(s) for s in states]
    transitions = _scan_transitions(states, scans) if scans else set()
    receipts = sorted(c["b"] for c in changes if c["net"] > 0)
    for hub, indices in groupby(range(len(states)), lambda i: base[i] in ("hub", "vendor")):
        if not hub:
            for i in indices:
                yield Span(states[i]["a"], states[i]["b"], base[i])
            continue
        ids = list(indices)
        first, last = ids[0], ids[-1]
        a, b = states[first]["a"], states[last]["b"]
        entered = first > 0 and base[first - 1] in ("field", "mapping")
        returned = last + 1 < len(base) and base[last + 1] in ("field", "mapping")
        windows = []
        if entered and returned and b - a <= 60:
            windows.append((a, b))
        else:
            if entered:
                windows.append((a, a + 10))
            if returned:
                windows.append((b - 12, b))
            # The buy/sell window can be left open. Anchor on arrival and
            # nearby receipts, never on every repeated frame of the window.
            previous = None
            for i in ids:
                if base[i] != "vendor":
                    continue
                lo, hi = states[i]["a"], states[i]["b"]
                if previous is None or lo - previous > 3:
                    windows.append((lo - 8, lo + 12))
                previous = hi
                left = bisect_left(receipts, max(a, lo - 3))
                right = bisect_right(receipts, min(b, hi + 3))
                windows.extend((t - 8, t + 10) for t in receipts[left:right])
        # Merge once so many consecutive wallet observations stay linear.
        merged = []
        for lo, hi in sorted(windows):
            if merged and merged[-1][1] >= lo:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        j = 0
        for i in ids:
            s = states[i]
            pos = s["a"]
            while True:
                while j < len(merged) and merged[j][1] <= pos:
                    j += 1
                stop = s["b"]
                active = j < len(merged) and merged[j][0] <= pos
                if j < len(merged):
                    stop = min(stop, merged[j][int(active)])
                if active and base[i] == "vendor":
                    name = "vendor"
                elif active:
                    name = "stash" if s["panel"] == "stash" else "route"
                elif i in transitions:
                    name = "market"
                else:
                    name = "uncertain"
                yield Span(pos, stop, name)
                if stop >= s["b"]:
                    break
                pos = stop


def measure(states, changes, xp_blocks, partial, last_gold, *, first_gold=None, status=None, scans=()):
    """Use confirmed increases once. An XP block is indivisible across a pause."""
    spans = list(classify(states, changes, scans=scans))
    times = Counter()
    starts, cumulative = [], [0.]
    for s in spans:
        starts.append(s.start)
        seconds = s.end - s.start
        times[s.activity] += seconds
        cumulative.append(cumulative[-1] + (seconds if s.grinding else 0))

    def work(t):
        i = bisect_right(starts, t) - 1
        if i < 0:
            return 0.
        s = spans[i]
        return cumulative[i] + (min(t, s.end) - s.start if s.grinding else 0)

    def active_at(t):
        i = bisect_right(starts, t) - 1
        return i >= 0 and t <= spans[i].end and spans[i].grinding

    # In the background the game is still attached. Returning to the map
    # often reveals a pickup made before alt-tab. A recorder outage, on the
    # other hand, has no defensible time attribution.
    def overlaps(activity):
        selected = [s for s in spans if s.activity in activity]
        ends = [s.end for s in selected]

        def check(a, b):
            i = bisect_right(ends, a)
            return i < len(selected) and selected[i].start < b
        return check

    interrupted = overlaps({"unobserved", "market"})
    background = overlaps({"away"})
    gross = earned = delayed = 0
    for change in changes:
        if change["net"] <= 0:
            continue
        gross += change["net"]
        a, b = change["a"], change["b"]
        if not active_at(b) or a < starts[0]:
            continue
        if interrupted(a, b):
            continue
        if change["visibility"] == "interrupted":
            # A capture failure alone is not evidence of an ordinary alt-tab.
            if not background(a, b) or work(b) <= work(a):
                continue
            delayed += change["net"]
        earned += change["net"]

    xp = grind_xp = mixed = covered = 0
    last_xp = None
    has_grind_xp = False
    for a, b, amount, _, _ in [*xp_blocks, *partial]:
        xp += amount
        covered += b - a
        last_xp = max(last_xp or b, b)
        seconds = work(b) - work(a)
        if seconds > 0:
            has_grind_xp = True
            grind_xp += amount
            if seconds < b - a - .001:
                mixed += amount

    visual = sum(s["b"] - s["a"] for s in states
                 if s.get("play") in ("tree", "paused", "normal", "still") and s["focus"] == "foreground")
    name = status or (spans[-1].activity if spans else "unobserved")
    # One opening observation is a baseline. The observation loop timestamps
    # the heartbeat a little later than the corresponding wallet crop.
    gold_known = last_gold is not None and (
        bool(changes) or first_gold is None or last_gold >= first_gold + 1
    )
    return Pace(
        name, name in FARM,
        Rates(cumulative[-1], earned if gold_known else None,
              grind_xp if has_grind_xp else None),
        Rates(sum(times.values()), gross if gold_known else None,
              xp if covered else None),
        dict(times), covered, bool(partial), mixed, last_xp, last_gold, visual, delayed,
    )
