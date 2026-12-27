"""Side channel for guarded inventory samples. Never produces a Reading or a balance."""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import blake2b
import json
import math
from pathlib import Path
from uuid import uuid4
import time

import currency_tab as ct
from currency_status import _valid_cells


@lru_cache(maxsize=1)
def _shared():
    return json.loads(Path(__file__).with_name("currency_catalog_exceptions.json")
                      .read_text(encoding="utf8"))["shared_art"]


def observed_stack(reader, tile, position, result):
    """Recover only an independent bag observation. No effect on wallet totals.

    White glints can join the numeral and defeat connected components. The
    original full-catalogue winner and runner must already be distinct, with
    the complete native bag font visible over an unobstructed crystal.
    """
    name, count, issue, score = result
    if (issue != "digits" or count is not None or score is None or not .89 <= score <= 1.00001
            or position not in ct.BAG or name not in ct.dedicated_tabs.GROUPS["essence"]):
        return result
    match = reader._matches.get(position)
    if (not match or match[0] != blake2b(tile[20:67, 2:67].tobytes(), digest_size=16).digest()
            or len(match[2]) != 3 or match[2][0] != name
            or match[2][1] != score or score - match[2][2] < .018):
        return result
    # Never route around a more specific registered artwork veto.
    if (name in reader.backgrounds or name in reader.base_art or ("bag", name) in reader.panel_art
            or name in ct.stack_guard.references().get("bindings", {}).get("bag", {})):
        return result
    printed = ct.stack_guard.text(tile)
    if printed:
        digits, first, line, end = printed
        if (len(digits) == 1 and 6 <= first <= 9 and line in (5, 6)
                and int(digits) <= ct.stack_marks.LIMITS.get(name, 0)
                and not ct.stack_proof.conflicting_suffix(tile, "bag", name, end)):
            value, error = ct.dedicated_tabs._exposed_crystal(tile, digits, end)
            if not error:
                return name, value, None, score
    return result


class Reader(ct.Reader):
    """Tap the existing row-major scan. Keep only the original slot decisions."""

    observation = None
    tab_observation = None
    _tab = _collect = None

    def _scan(self, pack, tab=None, **kwargs):
        self.tab_observation = self.observation = None
        self._tab = [] if tab is not None and kwargs.get("at") else None
        at = kwargs.get("at")
        self._collect = [] if at else None
        start = time.monotonic()
        try:
            result = super()._scan(pack, tab, **kwargs)
            if result is not None and self._collect is not None:
                self.observation = (at, start, self._collect)
                if self._tab is not None:
                    self.tab_observation = (result, kwargs.get("tab_layout", 1), self._tab)
            return result
        finally:
            self._tab = self._collect = None

    def read_slot(self, tile, position, fixed, *, bag):
        result = super().read_slot(tile, position, fixed, bag=bag)
        if bag and self._collect is not None:
            self._collect.append((position, observed_stack(self, tile, position, result)))
        elif not bag and self._tab is not None:
            self._tab.append((position, fixed, result))
        return result

    def _empty(self, position):
        # A count of zero may also be an interior square of large equipment.
        return self._vacant[position, None, True][2]


class ScreenSource(ct.ScreenSource):
    """Standalone equivalent when the paired-wallet worker is disabled."""

    def __init__(self, evidence=None):
        import mss
        self.evidence = evidence
        self.reader = Reader()
        self.screen = mss.mss()
        self.status = "Watching"
        self.bag = None


def _coverage(reader, rows, survivors):
    mask, items, reasons, art = [], [], [], []
    if len(rows) != len(ct.BAG):
        raise ValueError("incomplete grid")
    for i, (position, (name, count, issue, score)) in enumerate(rows):
        if position != ct.BAG[i]:
            raise ValueError("out of order grid")
        positive = name and count and not issue and name in ct.stack_marks.LIMITS
        if survivors is not None and (i, name, count) not in survivors:
            # The standard filter only tells us which positives survived.
            # Never expose a vetoed identity, count or vacancy.
            code = "c" if positive else "~"
        elif issue == ct.bag_units.SHARED or name in _shared():
            code = "s"
        elif issue in ("obscured", "unverified vacancy", "icon"):
            code = {"obscured": "o", "unverified vacancy": "u", "icon": "i"}[issue]
        elif count == 0 and not name and not issue:
            code = reader._empty(position)
        elif (name in ct.stack_marks.LIMITS and score is not None and math.isfinite(score)
              and 0 <= score <= 1.00001):
            if positive and int(count) == count and 0 < count <= ct.stack_marks.LIMITS[name]:
                code = "+"
            else:
                code = "h" if issue == "highlighted" else "q"
                reasons.append([i, issue or "invalid count"])
            items.append([i, name, int(count) if code == "+" else None, round(float(score), 7)])
        else:
            code = "?"
        # Only the high-peak path computed an icon key for THIS cell.
        # Preserve opaque visual changes even if two consecutive unknowns
        # have the same reason. No new hashing or matching from this key.
        if (survivors is None and code in "iqhs?" and score is not None
                and position in reader._matches):
            art.append([i, reader._matches[position][0].hex()])
        mask.append(code)
    return dict(mask="".join(mask), items=items, reasons=reasons, art=art)


def _paired_tab(reading, observation):
    # Interpret the very same decisions as paired-cells/v1 after publication.
    # Never use a totals projection, or a fixed label echoed on an icon failure.
    from paired_cells import _decision
    captured, layout, rows = observation
    grid = (*ct.FIXED.items(), *ct.TIER_SLOTS.items(), *((None, p) for p in ct.FLEX))
    if (captured is not reading or layout not in (1, 2) or len(rows) != len(grid)
            or len(grid) != 51):
        raise ValueError("unpaired tab")
    cells = []
    for (pos, fixed, raw), (expected, origin) in zip(rows, grid):
        if pos != origin or fixed != expected:
            raise ValueError("unexpected tab slot")
        try:
            decision = _decision(raw, fixed)
            kind = decision["kind"]
            item, n, reason = decision.get("item"), decision.get("count"), decision.get("reason")
            score = None
            if kind in ("stack", "quantity"):
                score = round(float(raw[3]), 7)
                if not (0 < score <= 1.00001 and item in ct.stack_marks.LIMITS):
                    raise ValueError
            elif kind != "empty":
                kind = "unknown"
        except (KeyError, ValueError, TypeError, OverflowError):
            kind, item, n, reason, score = "unknown", None, None, "invalid decision", None
        cells.append([*pos, fixed, kind, item, n, reason, score])
    return dict(layout=layout, cells=cells)


def sample(source, reading, interruption, pending):
    """Consume exactly once, after wallet publication and all original guards."""
    reader = source.reader
    observation, reader.observation = reader.observation, None
    tab = getattr(reader, "tab_observation", None)
    if tab is not None:
        reader.tab_observation = None
    status = source.status
    if (interruption and interruption != "feed unavailable") or not observation:
        reason = interruption or status
        if not interruption and status in ("Bag", "Bag unclear", "Check tab", "Reading"):
            reason = "grid unconfirmed"
        return {"gap": reason}
    at, mono, rows = observation
    if datetime.fromisoformat(at).utcoffset() != timedelta(0):
        raise ValueError("require capture UTC")
    paired = reading is not None
    filtered = status == "Move cursor"
    if (paired and status != "Reading") or (not paired and status not in
                                            ("Bag", "Bag unclear", "Check tab", "Move cursor")):
        return {"gap": "inconsistent guards"}
    survivors = None
    if filtered:
        survivors = set()
        frame = source.cells
        if (frame and _valid_cells(frame) and frame["cursor_filtered"] and frame["utc"] == at):
            survivors = {((c["row"]-1)*12+c["column"]-1, c["item"], c["quantity"])
                         for c in frame["items"]}
    result = _coverage(reader, rows, survivors)
    if interruption:
        result["warning"] = interruption
    result.update(utc=at, mono=mono, guard=status, cursor=filtered,
                  panel=reading.panel if paired else "other_stash" if status == "Check tab" else "bag",
                  held=bool(paired and (pending or reading.warnings or reading.unknown or reading.bag_aliases)))
    if paired and reading.panel == "currency" and not interruption:
        try:
            result["tab_v1"] = _paired_tab(reading, tab)
        except Exception:
            # Keep bag evidence even if an extension is unavailable.
            result["tab_gap"] = "unpaired tab"
    return result


class Publisher:
    def __init__(self, league, *, buffer=None):
        from inventory_feed import Writer
        self.writer = Writer(league, buffer=buffer)
        self.gap = self.opening = None
        self.gear_filter = None

    def poll(self, source, reading, interruption, pending):
        gear = getattr(source, "gear_frame", None)
        if gear is not None:
            source.gear_frame = None
        try:
            row = sample(source, reading, interruption, pending)
        except Exception:
            row = {"gap": "observer error"}
        gap = row.get("gap")
        if gear and (not interruption or interruption == "feed unavailable"):
            try:
                from gear_capture import Filter
                at, started, point = gear
                if not gap and row["utc"] != at:
                    raise ValueError("different capture")
                if self.gear_filter is None:
                    self.gear_filter = Filter()
                row["gear_v1"] = self.gear_filter.retain(point, row)
                if gap:
                    row.update(mono=started, utc=at)
                # Keep the independent, pointer-masked vacancy test diagnostic
                # outside gear_v1. Only the filtered mask can support a pair.
                if "bag" in point and "tab" in point and point["tab"][0] == "personal":
                    row["gear_bag_vacancy_v1"] = "".join(
                        "." if c == "." else "?" for c in point["bag"][0]
                    )
            except Exception:
                self.gear_filter = None
        else:
            self.gear_filter = None
        if gap:
            self.opening = None
            if gap == self.gap and "gear_v1" not in row:
                return
            if "gear_v1" not in row:
                row.update(mono=time.monotonic(), utc=datetime.now(timezone.utc).isoformat())
        else:
            self.opening = self.opening or uuid4().hex
            row["opening"] = self.opening
        self.writer.append(row)
        self.gap = None if "gear_v1" in row else gap
