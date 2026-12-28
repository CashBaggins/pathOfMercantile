"""Read-only teleprompter projections. All clocks are epoch seconds until display."""
import csv
import json
import logging
import math
import os
import sqlite3
from bisect import bisect_left, bisect_right
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import grind
import gold_returns
import session_eligibility
import area_evidence
import area_items
import inventory_value
import wealth
from gold_activities import map_scene
from observation_snapshot import read_snapshot
from gold_sessions import iso, period_starts, periods
from monitor_receipts import saved_copies
from wallet_feedback import latest_partial
from monitor_xp import XP
from session_review import differences, epoch, observed_states, partition_receipts, timeline

SHORT = ("Session", "15 min", "30 min", "1 hour", "2 hours")
LONG = ("Today", "24 hours", "3 days", "7 days", "League")
HUBS, UNRESOLVED = area_evidence.HUBS, area_evidence.UNRESOLVED
LIMIT = 7
MIN_RATE = 60


def hourly(value, seconds):
    return value * 3600 / seconds if value is not None and seconds >= MIN_RATE else None


def known(values):
    """Sum only a complete set of observed values, including genuine zeroes."""
    values = list(values)
    return math.fsum(values) if values and None not in values else None


@dataclass
class Row:
    label: str
    focus: float = 0
    bg: float = 0
    gap: float = 0
    town: float = 0
    home: float = 0
    unknown: float = 0
    gold: float | None = None
    timed: float | None = None
    div: float | None = None
    xp: int | None = None
    xp_focus: float = 0
    xp_span: float = 0
    xp_estimated: bool = False
    div_estimated: bool = False
    div_partial: bool = False
    div_provisional: bool = False
    current: bool = False
    gold_seconds: tuple | None = None
    area_code: str | None = None
    gold_estimated: bool = False
    vendor_gold: int | None = None  # Includes timed NPC sales already in gold. Never add the two.

    @property
    def span(self):
        return self.focus + self.bg + self.gap

    @property
    def field(self):
        return max(0, self.focus - self.town - self.home - self.unknown)

    @property
    def up(self):
        return 100 * self.focus / self.span if self.span else None

    @property
    def provisional(self):
        return self.current or self.focus < 120

    def rates(self, elapsed=False):
        t = self.span if elapsed else self.focus
        return (
            hourly(self.gold if elapsed else self.timed,
                   self.gold_seconds[int(elapsed)] if self.gold_seconds is not None else t),
            hourly(self.div, t),
            hourly(self.xp, self.xp_span if elapsed else self.xp_focus),
        )

    def add_time(self, kind, focus, seconds):
        if focus == "background":
            self.bg += seconds
        elif focus == "foreground":
            self.focus += seconds
            if kind == "town":
                self.town += seconds
            elif kind == "hideout":
                self.home += seconds
            elif kind in UNRESOLVED or kind in HUBS:
                self.unknown += seconds
        else:
            self.gap += seconds


@dataclass
class Board:
    latest: dict | None = None
    live: dict | None = None
    periods: dict = field(default_factory=dict)
    areas: list = field(default_factory=list)
    intervals: list = field(default_factory=list)
    wallet: dict = field(default_factory=dict)
    level: int | None = None
    place: str = ""
    warning: str = ""
    recorded_bar: bool = False
    progress: float | None = None
    last_progress: tuple | None = None
    sampled_at: float | None = None
    currency_evidence: dict = field(default_factory=dict)
    pace: grind.Pace | None = None
    receipts: tuple = field(default=(None, ()), repr=False)
    through: float | None = None
    sampled: float | None = None
    newest: str | None = None


def total(rows, label):
    """Recompute rates from pooled unrounded denominators. Never average row rates."""
    result = Row(label)
    for key in ("focus", "bg", "gap", "town", "home", "unknown", "xp_focus", "xp_span"):
        setattr(result, key, math.fsum(getattr(row, key) for row in rows))
    for key in ("gold", "timed", "div", "xp"):
        setattr(result, key, known(getattr(row, key) for row in rows))
    result.gold_estimated = any(row.gold_estimated for row in rows)
    result.xp_estimated = any(row.xp_estimated for row in rows)
    result.div_estimated = any(row.div_estimated for row in rows)
    result.div_provisional = any(row.div_provisional for row in rows)
    if result.div is None and any(row.div is not None and row.div > 0 for row in rows):
        result.div = math.fsum(row.div or 0 for row in rows)
        result.div_partial = True
    result.div_partial |= any(row.div_partial for row in rows)
    return result


def minutes(row):
    """Largest remainders on disjoint buckets keep every displayed subtotal additive."""
    values = [v / 60 for v in (row.bg, row.gap, row.town, row.home, row.unknown, row.field)]
    whole = [int(v) for v in values]
    order = sorted(range(len(whole)), key=lambda i: values[i] - whole[i], reverse=True)
    for i in order[: round(row.span / 60) - sum(whole)]:
        whole[i] += 1
    bg, gap, town, home, other, field_time = whole
    return (sum(whole), bg, gap, sum(whole[2:]), town, home, other, field_time)


def place(s):
    scene = s["scene"]
    return scene if scene and scene != "Atlas" and not map_scene(scene) else s["code"]


def gross(values):
    """Positive observed changes. Missing evidence stays unknown."""
    return known(max(0, n) if n is not None else None for n in values)


def _visit_changes(spans, *, check_zero=True):
    """Return the bag changes covered by a whole field visit, or None for a gap.

    A hidden inventory can separate two openings during observed play. It
    cannot supply either endpoint. Repeated frames of one opening count once.
    Changes are compared to the ledger below, never added to it.
    """
    if not spans[0].get("bag") or not spans[-1].get("bag"):
        return None
    previous = None
    end = spans[0]["a"]
    instance = spans[0]["scene"], spans[0].get("seed")
    separated = compared = False
    readings = {}
    changes = set()
    for s in spans:
        if (s["a"] != end or s["focus"] != "foreground" or s.get("panel")
                or s.get("entry") or s.get("login") or s.get("unreliable")
                or (s["scene"], s.get("seed")) != instance):
            return None
        end = s["b"]
        if s.get("wallet") == "hidden" and not s.get("bag"):
            separated = True
            continue
        if s.get("wallet") != "visible":
            return None
        if not s.get("bag"):
            # A pending frame inside an opening is not a new comparison.
            # A larger observed stack can contradict an apparent flat result.
            if any(n > previous.get(k, 0) for k, n in s.get("bag_items", {}).items()):
                return None
            continue
        try:
            view = json.loads(s["bag"])
            if not isinstance(view, dict) or view.get("stash") is not False:
                return None
            bag = inventory_value.counts(view.get("counts"))
        except (TypeError, ValueError):
            return None
        if previous is not None and (separated or previous != bag):
            compared = True
            for item in previous.keys() | bag.keys():
                delta = bag.get(item, 0) - previous.get(item, 0)
                if delta:
                    changes.add((s["a"], item, delta))
        if check_zero:
            readings[s["a"]] = bag
        previous, separated = bag, False
    if compared and check_zero:
        # A validated stack is a lower bound, never income. Compare it with
        # the full bag at capture time, even if it arrived after a later read.
        times = list(readings)
        for at, _, _, cells, tab in area_items._frames(spans, [s["a"] for s in spans]):
            bag = readings[times[bisect_right(times, at) - 1]]
            if not tab and any(n is not None and n > bag.get(item, 0) for _, item, n in cells):
                return None
    return changes if compared else None


def _currency_covered(visits, assigned, unplaced, gross_div, *, unresolved_receipts=()):
    """Check unplaced increases only inside the visit or on the same receipt."""
    for m in assigned:
        if m["div"] is None or m.get("t") in unplaced or m.get("confirmed") in unresolved_receipts:
            return False
        if ("confirmed" in m or m.get("inferred")) and m.get("confirmed") is None:
            return False
    if any(bisect_left(unplaced, v[0]["a"]) < bisect_left(unplaced, v[-1]["b"]) for v in visits):
        return False
    # Settled estimates (including allocated receipts) already have their own
    # evidence. A direct bag movement, or a claim of zero, needs bag coverage.
    direct = {(m["t"], m["item"], m.get("delta")) for m in assigned
              if not m.get("inferred") and m.get("t") is not None and m.get("item")}
    if gross_div and not direct:
        return True
    observed = set()
    for spans in visits:
        changes = _visit_changes(spans, check_zero=not gross_div)
        if changes is None:
            return False
        observed.update(changes)
    return direct == observed


def area_rows(states, changes, moves, blocks, active, samples=(), *, settled=True, limit=LIMIT, wallet_rows=None):
    """Group revisits by log ID. Charge only short, round-trip hideout visits."""
    links = gold_returns.links(states, changes, rows=wallet_rows)
    visits = []
    for s in states:
        code = s["code"] if s["focus"] != "unobserved" else ""
        if not visits or visits[-1][0] != code:
            visits.append((code, []))
        visits[-1][1].append(s)
    field_visits = {}
    previous_field = None
    rows = {}
    stops = {}
    for i, (code, spans) in enumerate(visits):
        kind = spans[0]["kind"]
        if not code or kind in UNRESOLVED:
            continue
        if kind in HUBS:
            previous_field = None
            if (
                kind != "hideout"
                or not 0 < i < len(visits) - 1
                or spans[-1]["b"] - spans[0]["a"] > 60
                or visits[i - 1][0] != visits[i + 1][0]
                or visits[i - 1][0] not in rows
            ):
                continue
            row = rows[visits[i - 1][0]]
            left = gold_returns.instance(visits[i - 1][1][-1])
            if left and left == gold_returns.instance(visits[i + 1][1][0]):
                stops.setdefault(left, []).append((spans[0]["a"], spans[-1]["b"]))
        else:
            row = rows.pop(code, Row(code, area_code=code))
            rows[code] = row
            row.current = active and i == len(visits) - 1
            # Only a known departure separates visits for coverage. Missing
            # spans leave a hole between endpoints without adding to the clock.
            if previous_field != code:
                field_visits.setdefault(code, []).append([])
            field_visits[code][-1].extend(spans)
            previous_field = code
            for s in spans:
                if place(s) != code:
                    row.label = place(s)
        for s in spans:
            row.add_time(kind, s["focus"], s["b"] - s["a"])
    recent = list(rows.items())[::-1][:limit]
    moves = list(area_evidence.area_parts(moves))
    # First sight determines visit overlap. A later wallet check can confirm
    # several movements together even when they were first seen separately.
    unresolved = [m for m in moves if not m["area"] and not m.get("non_field")
                  and not m.get("area_offset") and m.get("delta", 1) > 0]
    unplaced = sorted(m["t"] for m in unresolved if m.get("t") is not None)
    unresolved_receipts = {m["confirmed"] for m in unresolved if m.get("confirmed") is not None}
    for code, row in recent:
        gold = [
            e["net"]
            for e in changes
            if e["code"] == code
            and not (e["mixed"] or e["away"] or e["panels"] or e["label"] == "Interrupted")
        ]
        # Only include NPC money if this row also includes the return time.
        # Other associated sales are available separately in the review.
        estimates, vendor = [], []
        for e in changes:
            link = links.get(e.get("seq"))
            if not link or link["code"] != code:
                continue
            if link["source"] == "vendor":
                vendor.append(link["amount"])
                key = code, link["level"], link["seed"]
                if not any(a <= e["a"] and e["b"] < b for a, b in stops.get(key, ())):
                    continue
            estimates.append(link["amount"])
        row.vendor_gold = sum(vendor) if vendor else None
        row.gold_estimated = bool(estimates)
        row.gold = row.timed = gross(gold + estimates)
        assigned = [m for m in moves if m["area"] == code]
        row.div = gross(m["div"] for m in assigned if m["div"] is not None)
        row.div_estimated = any(m.get("inferred") or ("confirmed" in m and m["confirmed"] is None)
                                for m in assigned)
        row.div_provisional = any(m.get("provisional") for m in assigned)
        row.div_partial = not settled or row.div_provisional or not _currency_covered(
            field_visits[code], assigned, unplaced, row.div, unresolved_receipts=unresolved_receipts
        )
        if row.div is None or row.div == 0:
            row.div = None if row.div_partial else 0.0
        observed = [b for b in samples if b[4] == code]
        exact = [b for b in blocks if b[4] == code]
        # One denominator for the three area pairs, including short hideout returns.
        if observed or exact:
            partial = outside_levels(observed, exact)
            # Milestones measure net advancement. Add back only observed losses
            # within those brackets, leaving the session's net pace untouched.
            losses = sum(-b[2] for b in observed if b[2] < 0 and b not in partial)
            row.xp = sum(b[2] for b in exact) + losses + sum(max(0, b[2]) for b in partial)
            row.xp_estimated = bool(partial or losses)
            row.xp_focus, row.xp_span = row.focus, row.span
    return [row for _, row in recent]


def interval_rows(states, gold, moves, start, end, step, checks=()):
    """Seven trailing windows. Boundaries belong to the newer row exactly once."""
    if step not in (5, 10, 15):
        raise ValueError("Invalid interval size")
    gaps = [s for s in states if s["focus"] == "unobserved" and s["b"] - s["a"] >= 1]
    reads = [(epoch(r["observed_utc"]), r) for r in gold]
    rows = []
    for i in range(LIMIT):
        a, b = max(start, end - (i + 1) * step * 60), end - i * step * 60
        if a >= b:
            break

        def inside(t):
            return a <= t and (t < b or (i == 0 and t == b))

        row = Row(f"{datetime.fromtimestamp(a):%H:%M}–{datetime.fromtimestamp(b):%H:%M}")
        for s in states:
            seconds = min(b, s["b"]) - max(a, s["a"])
            if seconds > 0:
                row.add_time(s["kind"], s["focus"], seconds)
        measured, eligible = [], []
        for t, r in reads:
            if not inside(t) or r["net"] is None:
                continue
            measured.append(r["net"])
            if r["previous_utc"] and not any(t >= g["a"] and epoch(r["previous_utc"]) < g["b"] for g in gaps):
                eligible.append(r["net"])
        row.gold = known(measured)
        row.timed = known(eligible) if not any(measured) or any(eligible) else None
        amounts = [m["div"] for m in moves if inside(m["t"])]
        # An unchanged paired check is positive evidence. A silent reader is not.
        row.div = known(amounts) if amounts else (0 if any(inside(t) for t in checks) else None)
        rows.append(row)
    return rows


def xp_blocks(db, levels, end, cohort=None):
    """Only completed consecutive thresholds in one uninterrupted recorded session."""
    blocks = []
    for (a, level), (b, next_level) in zip(levels, levels[1:]):
        if next_level != level + 1 or not a < b <= end:
            continue
        sid = db.execute("SELECT id FROM gold_sessions WHERE start<=? AND seen>=?", (a, b)).fetchone()
        if not sid or (cohort is not None and not cohort[sid[0]]["included"]):
            continue
        times = list(
            db.execute(
                """SELECT focus, area, min(stop,?)-max(start,?) FROM gold_states
               WHERE session=? AND start<? AND stop>?""",
                (b, a, sid[0], b, a),
            )
        )
        if any(f == "unobserved" for f, _, _ in times) or not math.isclose(
            sum(t for _, _, t in times), b - a, abs_tol=0.001
        ):
            continue
        focused = sum(t for f, _, t in times if f == "foreground")
        codes = {code for _, code, _ in times}
        if focused:
            blocks.append(
                (a, b, XP[next_level] - XP[level], focused, codes.pop() if len(codes) == 1 else None)
            )
    return blocks


def bar_points(source, board, fallback):
    """Use one source per session. Older recorder processes lack the XP trace key."""
    points = []
    for span in source:
        if not span.get("trace"):
            continue
        try:
            trace = json.loads(span["trace"])
        except (TypeError, ValueError):
            continue
        if not isinstance(trace, dict) or "xp_bar" not in trace:
            continue
        board.recorded_bar = True
        point = session_eligibility.xp_sample(trace, span["start"])
        if point is None:
            continue
        t, pct = point
        if not points or t > points[-1][0]:
            # The same sample can remain in successive inventory/panel states.
            points.append((span["start"], pct))
            board.sampled_at = t
    return points if board.recorded_bar else fallback


def current_progress(board, points, levels, states, start, seen, end):
    """Retain a historical bar, but never project an ETA across a focus break."""
    if not points:
        return
    t, pct = points[-1]
    stamp = board.sampled_at if board.sampled_at is not None else t
    if not start <= stamp <= end or (levels and stamp < levels[-1][0]):
        return
    since = [s for s in states if s["b"] > stamp]
    if any(s.get("login") and s["a"] > stamp for s in since):
        return
    board.last_progress = stamp, pct
    if (end-stamp <= 30 and end-seen <= 4 and not board.live["ended"]
            and board.live.get("focus") == "foreground"
            and all(s["focus"]=="foreground" for s in since)):
        board.progress = pct


def bar_blocks(states, levels, points):
    """Estimate adjacent XP deltas inside a continuous focused visit only."""
    previous = None
    i = 0
    for s in states:
        code = s["code"]
        eligible = code and s["focus"] == "foreground"
        if not eligible or s.get("entry") or s.get("login") or (previous and previous[3] != code):
            previous = None
        while i < len(points) and points[i][0] < s["b"]:
            t, pct = points[i]
            i += 1
            if not eligible or t < s["a"]:
                continue
            j = bisect_right(levels, (t, 101)) - 1
            if j < 0:
                continue
            start, level = levels[j]
            # Client.txt is second-resolution. Let the HUD finish wrapping.
            if not 1 <= level < 100 or t - start < 2:
                continue
            value = XP[level] + round((XP[level+1] - XP[level]) * pct / 100)
            if previous:
                a, old, prior, _, last_pct = previous
                if 0 < t-a <= 12:
                    if old == level:
                        yield a, t, value-prior, t-a, code
                    elif old+1 == level and a < start < t and pct < last_pct:
                        # Split at the milestone so the confirmed bracket can replace
                        # its portion without swallowing progress on the new level.
                        yield a, start, XP[level]-prior, start-a, code
                        yield start, t, value-XP[level], t-start, code
            previous = t, level, value, code, pct


def outside_levels(samples, complete):
    """The client log takes precedence over HUD estimates for the same time."""
    return [p for p in samples if not any(p[0] < b[1] and b[0] < p[1] for b in complete)]


def set_xp(row, blocks, samples=()):
    partial = outside_levels(samples, blocks)
    row.xp_estimated = bool(partial)
    blocks = [*blocks, *partial]
    if blocks:
        row.xp = sum(b[2] for b in blocks)
        row.xp_focus = sum(b[3] for b in blocks)
        row.xp_span = sum(b[1] - b[0] for b in blocks)


def last_tabs(db, end):
    """Use successful checkpoints, even if no ledger quantities changed."""
    cols = {r[1] for r in db.execute("PRAGMA table_info(currency_checks)")}
    if not cols:
        return {}
    field = "coverage" if "coverage" in cols else "NULL"
    times = {}
    for at, raw in db.execute(f"SELECT confirmed_utc,{field} FROM currency_checks "
                              "WHERE confirmed_utc<=? ORDER BY confirmed_utc DESC", (iso(end),)):
        try:
            panel = json.loads(raw)["panel"] if raw else "currency"
            times.setdefault(panel, epoch(at))
        except (TypeError, KeyError, ValueError):
            continue
    return times


def price_clocks(folder, view):
    """Show actual quote age when available. Never reset it at revaluation or replay."""
    market = view.market
    clocks = dict(feed_at=epoch(view.reference_stamp) if view.reference_stamp else None,
                  scan_at=None, missing=view.mark["missing"], scan_count=view.mark["ScanPriced"])
    if market and market.source == "Scan":
        for kind in ("prices", "result"):
            for path in (folder/"live"/"plans").glob(f"desk-*-{market.scan_id}.{kind}.json"):
                try:
                    result = json.loads(path.read_text(encoding="utf-8-sig"))
                    if result["scan_id"] == market.scan_id:
                        clocks["scan_at"] = epoch(result["oldest_utc"])
                        return clocks
                except (OSError, TypeError, KeyError, ValueError):
                    continue
    if market:
        clocks["scan_logged"] = epoch(market.stamp)
        clocks["replay"] = market.source != "Scan"
    return clocks


def attach_wallet(board, view, feed, start, end):
    """Reject a torn save or cross-session projection instead of inventing a flat period."""
    live, m = board.live, view.mark
    if (
        not live
        or m.get("SessionID") != live["id"]
        or not view.receipts
        or view.receipts[-1][0] > end
        or any(a[0] > b[0] for a, b in zip(view.receipts, view.receipts[1:]))
    ):
        board.warning = "Waiting for wallet"
        return []
    factor = m["rates"].get(wealth.EX)
    if not factor:
        board.warning = "No exchange rate"
        return []
    stamp = m.get("ChangedAt")
    read = feed.get("last_read") if feed.get("session") == live["id"] else None
    through = max(stamp or 0, read if read and read <= end else 0)
    for name, row in board.periods.items():
        value = m["SessionEx"] if name == "Session" else m["PeriodEx"].get(name)
        cutoff = start if name == "Session" else m["PeriodStarts"][name]
        if value is not None and through and through >= cutoff:
            row.div = value * factor
    events = partition_receipts(view.receipts, view.movements, start, end, m["rates"],
                                between=getattr(view, "between", {}))
    net = board.periods["Session"].div
    if net is not None and not math.isclose(
        net, math.fsum(e["div"] for e in events if e["div"] is not None), abs_tol=1e-8
    ):
        board.warning = "Check attribution"
        events = []  # Never distribute a discrepancy across areas.
    board.wallet = dict(
        total=m["TotalDiv"],
        total_ex=m["TotalEx"],
        priced=m["Priced"],
        held=m["Held"],
        estimated=m.get("BagEstimate"),
        session=live["id"],
        session_div=net,
        session_ex=m["SessionEx"] if net is not None else None,
        changed_at=stamp,
        change_ex=m.get("ChangeEx"),
        change_div=m["ChangeEx"] * factor if m.get("ChangeEx") is not None else None,
    )
    return events


def play_states(source, states, seen):
    """Keep the most recent zero-duration publication for the indicator only."""
    view = list(states)
    if source and source[-1]["start"] == seen:
        # timeline normally omits a freshly published transition until the
        # next heartbeat. Decode it like any other state without adding time.
        row = dict(source[-1], stop=seen + 1)
        current = next(timeline([row], seen, seen + 1))
        view.append(dict(current, b=seen))
    by_start = {row["start"]: row.get("trace") for row in source}
    for s in view:
        raw = by_start.get(s["a"])
        if isinstance(raw, str) and '"play"' in raw:
            try:
                signal = json.loads(raw).get("play")
            except (AttributeError, TypeError, ValueError):
                signal = "unavailable"
            s = dict(s, play=signal)
        yield s


@lru_cache(maxsize=512)
def _capture_pairs(path, mtime_ns, size):
    """Cache completed local timing files by revision, never an in-flight parse error."""
    trace = json.loads(path.read_text(encoding="utf-8"))
    run = trace["run"]
    scan = run["last_scan_id"]
    if (trace["role"] != "capture" or type(scan) is not int or scan < 0
            or not all(isinstance(run[k], str) and run[k]
                       for k in ("session", "capture_id", "league", "service"))):
        return None, ()
    # One file belongs to one capture. A retry, skipped lot or broken
    # publication severs adjacency. Never join by scan number across files.
    pairs = []
    previous = pending = None
    last_utc = last_mono = None
    prefix = f"scan_{scan:06d}_"
    for event in trace["events"]:
        if not isinstance(event, dict):
            break
        name = event.get("event")
        if name in ("closing_exchange", "early_boundary", "aborted", "finished"):
            break
        t, mono = event.get("utc_ns"), event.get("mono_ns")
        if type(t) is not int or (last_utc is not None and t < last_utc):
            break  # Keep previously supported pairs on a broken clock.
        last_utc = t
        if mono is not None:
            if type(mono) is not int or (last_mono is not None and mono < last_mono):
                break
            last_mono = mono
        if name == "book_read":
            if pending:
                previous = None
            lot = event.get("lot")
            if not isinstance(lot, str) or not lot.startswith(prefix) or not lot[len(prefix):].isdecimal():
                previous = pending = None
                continue
            pending = (lot, int(lot[len(prefix):]), t)
        elif name == "image_published" and pending and pending[0] == event.get("lot"):
            _, index, read = pending
            if previous and previous[0] + 1 == index and previous[2] < read:
                pairs.append((previous[1] / 1e9, read / 1e9, scan, t / 1e9))
            previous, pending = (index, read, t), None
        else:
            previous = pending = None
    return run["league"], tuple(pairs)


def scan_windows(folder, start, seen):
    """Candidate UTC epoch bounds for replay after capture publishes its trace.

    Each pair needs both book reads and publication by seen. These are
    scanner observations, never proof of attention, a fill or proceeds.
    """
    folder = Path(folder)
    pairs = set()
    try:
        config = folder / "league.json"
        league = json.loads(config.read_text(encoding="utf-8-sig"))["league"] if config.exists() else None
        # Windows directory entries include file metadata. Avoid reopening
        # the full history of immutable traces on each dashboard tick.
        with os.scandir(folder / "live" / "timing") as entries:
            for entry in entries:
                if not entry.name.startswith("capture-") or not entry.name.endswith(".json"):
                    continue
                try:
                    stat = entry.stat()
                    name, windows = _capture_pairs(Path(entry.path), stat.st_mtime_ns, stat.st_size)
                except (OSError, ValueError, TypeError, KeyError, OverflowError):
                    continue
                if league is None or league == name:
                    pairs.update((a, b, scan) for a, b, scan, published in windows
                                 if start <= a < b <= published <= seen)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return sorted(pairs)


def read_current(path, now, levels, xp_points=(), prior=None):
    """One short consistent read. Fetch the XP freshness window and its opening span.

    No cohort, inventory, milestone log, Atlas replay or valuation under the lock.
    Historical eligibility (including empty closed sessions) belongs to read_board.
    """
    end = now.timestamp()
    board = Board(sampled=end)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.12)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        session = db.execute("SELECT * FROM gold_sessions WHERE start<=? ORDER BY start DESC LIMIT 1",
                             (end,)).fetchone()
        # The view orders by wallet.rowid. With wallet_time SQLite otherwise
        # sorts the entire event history under the recorder's read lock.
        latest = db.execute("""SELECT * FROM gold_events WHERE seq=(
            SELECT rowid FROM wallet NOT INDEXED WHERE observed_utc<=?
            ORDER BY rowid DESC LIMIT 1)""", (iso(end),)).fetchone()
        if session:
            sid = session["id"]
            seen = min(end, session["seen"])
            cutoff = max(session["start"], seen - 30)
            fields = "start,stop,focus,wallet_state,area,scene,trace"
            source = db.execute(f"SELECT {fields} FROM gold_states WHERE session=? AND start BETWEEN ? AND ? "
                                "ORDER BY start", (sid, cutoff, seen)).fetchall()
            opening = db.execute(f"SELECT {fields} FROM gold_states WHERE session=? AND start<? "
                                 "ORDER BY start DESC LIMIT 1", (sid, cutoff)).fetchone()
    board.latest = dict(latest) if latest else None
    if not session:
        return board
    live = board.live = dict(session, seen=seen, focus=None, wallet_state=None)
    if (live["last_read"] or 0) > end:
        live["last_read"] = None
    source = [dict(s) for s in ([opening] if opening else []) + source]
    if source:
        live.update({k: source[-1][k] for k in ("focus", "wallet_state", "area", "scene")})
        board.place = place(dict(code=live["area"] or "", scene=live["scene"]))
        if live["scene"] == "Atlas":
            for s in reversed(source):
                if s["area"] == live["area"] and s["scene"] and s["scene"] != "Atlas":
                    board.place = place(dict(code=s["area"], scene=s["scene"]))
                    break
    levels = [(t, n) for t, n in levels if t <= end]
    board.level = levels[-1][1] if levels else None
    states = list(timeline(source, source[0]["start"] if source else cutoff, seen))
    # A just-published zero-duration transition can itself be a login boundary.
    if source and source[-1]["start"] == seen and inventory_value.add_context(
            {}, source[-1]["trace"]).get("login"):
        board.recorded_bar = True
        return board
    same = prior and prior.live and prior.live["id"] == sid and cutoff <= prior.live["seen"] <= seen
    points = bar_points(source, board, ())
    if same:
        board.recorded_bar |= prior.recorded_bar
    if not board.recorded_bar and same:
        points = xp_points
    if not points and same and prior.last_progress and not any(s.get("login") for s in states):
        points = [prior.last_progress]
    current_progress(board, points, levels, states, live["start"], seen, end)
    return board


def read_board(path, now, feed, levels, step=10, xp_points=(), *, atlas=None):
    """One SQLite snapshot. No screenshots, remote fetches, writes or simulated rows."""
    end = now.timestamp()
    board = Board(sampled=end)
    with read_snapshot(path) as db:
        latest = db.execute(
            "SELECT * FROM gold_events WHERE observed_utc<=? ORDER BY seq DESC LIMIT 1", (iso(end),)
        ).fetchone()
        board.latest = dict(latest) if latest else None
        session = db.execute(
            "SELECT * FROM gold_sessions WHERE start<=? ORDER BY start DESC LIMIT 1", (end,)
        ).fetchone()
        if not session:
            return board
        board.newest = newest = session["id"]
        cohort = session_eligibility.assess(db, until=end)
        if cohort[session["id"]]["status"] in ("empty", "unknown"):
            session = db.execute("SELECT * FROM gold_sessions WHERE id=?",
                                 (session_eligibility.latest(cohort),)).fetchone()
            if not session:
                return board
        live = board.live = dict(session)
        start, seen = live["start"], min(end, live["seen"])
        board.through = live["seen"] = seen
        if (live["last_read"] or 0) > end:
            live["last_read"] = None
        sid = live["id"]
        source = [
            dict(s)
            for s in db.execute(
                "SELECT * FROM gold_states WHERE session=? AND start<=? ORDER BY start", (sid, seen)
            )
        ]
        if sid == newest:
            board.receipts = saved_copies(source, live, end)
            scope, copies = board.receipts
            if atlas is not None and (copies or atlas.needed(scope)):
                try:
                    setup = atlas.setup(db, source, live, scope[1], end)
                    board.receipts = scope, copies, setup
                except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
                    # Never let an older damaged record hide a valid fresh receipt.
                    logging.warning("Tablet history unavailable (%s)", type(exc).__name__)
        live.update(focus=None, wallet_state=None)
        if source:
            live.update({k: source[-1][k] for k in ("focus", "wallet_state", "area", "scene")})
        states = observed_states(source, start, seen)
        if states:
            board.place = place(states[-1])
            if states[-1]["scene"] == "Atlas":
                board.place = next((place(s) for s in reversed(states)
                                    if s["code"] == board.place and place(s) != board.place), board.place)
        gold = list(
            db.execute(
                """SELECT * FROM gold_events WHERE session=? AND observed_utc>=? AND observed_utc<=?
               ORDER BY observed_utc, seq""",
                (sid, iso(start), iso(end)),
            )
        )
        # Time windows align to local midnight or rolling seconds, never rounded UI clocks.
        starts = {"Session": start, **period_starts(now)}
        levels = [(t, n) for t, n in levels if t <= end]
        if levels:
            board.level = levels[-1][1]
        blocks = xp_blocks(db, levels, end, cohort)
        points = bar_points(source, board, xp_points)
        current_progress(board, points, levels, states, start, seen, end)
        sampled = list(bar_blocks(states, levels, points))
        for name, p in periods(db, now, sid, cohort=cohort).items():
            row = board.periods[name] = Row(name, p.foreground, p.background, p.unobserved)
            row.gold_seconds = p.gold_foreground, p.gold_elapsed
            if p.intervals:
                row.gold = p.net
                if p.timed_changes or not p.untimed:
                    row.timed = p.net - p.untimed
            set_xp(row, [b for b in blocks if b[0] >= starts[name]],
                   [b for b in sampled if b[0] >= starts[name]])
        current = board.periods["Session"]
        partition = Row("Session")
        for s in states:
            partition.add_time(s["kind"], s["focus"], s["b"] - s["a"])
        if not all(
            math.isclose(getattr(current, k), getattr(partition, k), abs_tol=0.01)
            for k in ("focus", "bg", "gap")
        ):
            raise ValueError("Session time does not balance")
        current.town, current.home, current.unknown = partition.town, partition.home, partition.unknown
        checks = []
        area_moves = []
        try:
            view = wealth.report(path.parent, db=db, now=now)
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='currency_checks'").fetchone():
                checks = [
                    epoch(r[0])
                    for r in db.execute(
                        "SELECT confirmed_utc FROM currency_checks WHERE confirmed_utc BETWEEN ? AND ? ORDER BY confirmed_utc",
                        (iso(start), iso(end)),
                    )
                ]
                if checks and (feed.get("session") != sid or (feed.get("last_read") or 0) < checks[-1]):
                    feed = dict(session=sid, last_read=checks[-1])
            moves = attach_wallet(board, view, feed, start, end)
            if board.wallet and not board.warning:
                _, anchors = inventory_value.anchors(db, view.receipts, start, end, states)
                located, estimates = area_evidence.display(
                    path.parent, sid, start, states, moves, anchors, view.mark["rates"]
                )
                board.currency_evidence = area_evidence.summary(located, estimates)
                board.currency_evidence["provisional"] = sum(bool(p.get("provisional")) for p in estimates)
                area_moves = located + estimates
            if not board.wallet or board.warning:
                checks = []
            else:
                checks = [t for t in checks if t > view.receipts[0][0]]
            board.wallet["recorded_partial"] = latest_partial(view.receipts, start, end)
            board.wallet.update(price_clocks(path.parent, view))
        except (csv.Error, ValueError, KeyError, OSError, TypeError, sqlite3.Error) as exc:
            logging.warning("Wallet unavailable: %s", exc)
            board.warning, moves, checks = "Check wallet", [], []
        # A price or valuation failure cannot erase observations of either panel.
        samples = [s["a"] for s in states if s.get("bag")]
        tabs = last_tabs(db, end)
        board.wallet["recorded_bag"] = max(samples+list(tabs.values()), default=None)
        board.wallet["recorded_tab"] = tabs
    changes = list(differences(gold, states))
    complete = [b for b in blocks if b[0] >= start and b[1] <= seen]
    status = "stopped" if live["ended"] is not None else "stale" if end - seen > 4 else None
    board.pace = grind.measure(
        list(play_states(source, states, seen)), changes, complete, outside_levels(sampled, complete),
        live["last_read"], first_gold=epoch(gold[0]["observed_utc"]) if gold else None,
        status=status, scans=scan_windows(path.parent, start, seen),
    )
    board.areas = area_rows(
        states,
        changes,
        area_moves,
        [b for b in blocks if b[0] >= start],
        live["ended"] is None and end - seen <= 4,
        sampled,
        wallet_rows=gold,
        settled=bool(board.wallet and not board.warning and board.wallet.get("session_div") is not None),
    )
    board.intervals = interval_rows(states, gold, moves, start, end, step, checks)
    return board
