"""Optional human labels for individual failed counts on guarded Currency pairs.

These are private annotations. Never substitute them into a Reading, a bag
sighting, an edit, a wallet receipt or a funding calculation.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import stack_guard
import stack_marks

VERSION = "native-en-1440-stack-1"
LIMIT = 96


@dataclass(frozen=True)
class Tile:
    name: str
    place: str
    layout: int
    at: str = field(compare=False)
    rgb: bytes = field(repr=False)
    suggestion: int | None = None

    @property
    def surface(self):
        return "bag" if self.place.startswith("Bag ") else "fixed" if self.place == "Tab" else "flex"

    @property
    def limit(self):
        return stack_marks.LIMITS.get(self.name, 0) if self.surface == "bag" else 5000

    @property
    def key(self):
        # Position and time describe the observation. Neither is part of the
        # reusable label. The full pixels include the badge and all suffixes.
        header = json.dumps([VERSION, self.surface, self.layout, self.name]).encode()
        return sha256(header + self.rgb).hexdigest()


def _suggest(reader, tile, name, panel):
    """Re-segment with exact stencils. Only offer an answer for human review."""
    from currency_tab import covered_suffix, trailing_outline

    marks = stack_guard._print(tile)
    word = stack_guard.text(tile, marks)
    if not word or len(word[0]) < 2:
        return None
    base = stack_marks.TIERS.get(name, (name, 1))[0]
    groups = reader._segments.get((False, tile[:28, :65].tobytes()))
    if not groups:
        return None
    for x, _, glyph, prior in groups:
        if prior and prior != "".join(d for u, _, d in marks if x <= u < x+glyph.shape[1]):
            return None
        if x >= word[3] and stack_marks.k_shape(glyph):
            return None
    rebuilt = [(x, y, reader.digits[d], d) for x, y, d in marks]
    value = reader._integer(tile, base, panel, rebuilt, item=name)
    if value == int(word[0]):
        return stack_guard.verify(tile, panel, name, groups, value, covered_suffix, trailing_outline)


def capture(reader, tile, name, score, place, layout, at):
    """Called only for an occupied 'digits' hold. Never infer name from socket."""
    if (not name or score is None or not .89 <= score <= 1.00001
            or layout not in (1, 2) or tile.shape != (68, 68, 3)):
        return None
    base, tier = stack_marks.TIERS.get(name, (name, 1))
    if base in stack_marks.FAMILIES and stack_marks.badge(tile) != tier:
        return None
    bag = place.startswith("Bag ")
    maximum = stack_marks.LIMITS.get(name, 0) if bag else 5000
    if maximum < 2:
        return None
    try:
        n = _suggest(reader, tile, name, "bag" if bag else "tab")
    except Exception:
        # The optional suggestion must never interrupt a guarded wallet read.
        n = None
    return Tile(name, place, layout, at or datetime.now(timezone.utc).isoformat(),
                tile.tobytes(), n if n and n <= maximum else None)


class Reviews:
    """Keep one dated pair's held cells in memory and labels local to the profile."""

    def __init__(self, folder):
        self.path = folder / "live" / "stack-labels.json"
        self.labels = {}
        self.error = ""
        try:
            with self.path.open("rb") as f:
                rows = json.loads(f.read(65537))
            if (not isinstance(rows, list) or len(rows) > LIMIT or self.path.stat().st_size > 65536
                    or any(not isinstance(row, dict) or type(row.get("count")) is not int
                           or not all(isinstance(row.get(k), str)
                                      for k in ("key", "name", "place", "at", "confirmed"))
                           for row in rows)):
                raise ValueError
            self.labels = {row["key"]: row for row in rows}
            if len(self.labels) != len(rows):
                raise ValueError
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            self.labels = {}
            self.error = "Saved labels unavailable. Review applies only to this view."
        self.view = None
        self.counts = {}
        self.live = False

    def _save(self, records):
        rows = list(records.values())[-LIMIT:]
        self.path.parent.mkdir(exist_ok=True)
        data = json.dumps(rows, separators=(",", ":")).encode()
        if len(data) > 65536:
            raise OSError("Label file too large")
        tmp = NamedTemporaryFile(dir=self.path.parent, delete=False)
        try:
            with tmp:
                tmp.write(data)
            os.replace(tmp.name, self.path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        self.labels = {row["key"]: row for row in rows}

    def observe(self, reading, matches, automatic):
        # Opening the audit pauses polling. Keep the dated snapshot available
        # for annotation, but never call it current after loss of visibility.
        self.live = False
        if reading is None:
            return
        if (matches < 3 or not reading.stack_tiles
                or reading.scope_issue() or reading.panel != "currency"):
            self.view = None
            self.counts.clear()
            return
        self.view = reading
        self.counts.clear()
        if automatic and self.labels:
            for tile in reading.stack_tiles:
                row = self.labels.get(tile.key)
                if row and row["name"] == tile.name and row["count"] == tile.suggestion:
                    self.counts[tile] = row["count"]
        self.live = True

    def confirm(self, view, tile, n):
        if view is not self.view or view is None or tile not in view.stack_tiles:
            raise ValueError("The observed pair changed. Review the new stack.")
        if type(n) is not int or not 1 <= n <= tile.limit:
            raise ValueError(f"Enter a whole stack from 1 to {tile.limit}.")
        # A different human reading can annotate this view only. Retire a
        # conflicting stored label rather than silently restoring it later.
        records = self.labels.copy()
        records.pop(tile.key, None)
        if n == tile.suggestion and not self.error:
            records[tile.key] = dict(key=tile.key, name=tile.name, place=tile.place,
                                     count=n, at=tile.at, confirmed=datetime.now(timezone.utc).isoformat())
        if records != self.labels:
            self._save(records)
        if n != tile.suggestion:
            self.counts = {t: value for t, value in self.counts.items() if t.key != tile.key}
        self.counts[tile] = n

    def forget(self, key):
        if key in self.labels:
            self._save({k: v for k, v in self.labels.items() if k != key})
        self.counts = {tile: n for tile, n in self.counts.items() if tile.key != key}

    def split(self, name):
        """Sum only the current pair. No claim of ownership or hidden stock."""
        v = self.view
        if (not v or not v.scope or v.scope.unrestricted or v.scope.warnings != v.warnings
                or name not in v.stash or name in v.bag_aliases or name in v.unknown):
            return None
        selected = [t for t in v.stack_tiles if t.name == name]
        if not selected or any(t not in self.counts for t in selected):
            return None
        # A second unresolved cell for this item, or an unresolved tier in
        # flexible storage, can still hide part of the amount.
        tab = bag = holds = 0
        for pos, item, quantity, issue in v.scope.positions[1:]:
            if item is None and issue:
                return None
            if item != name:
                continue
            if issue:
                if issue != "digits":
                    return None
                holds += 1
            elif pos < 0:
                tab += quantity
            else:
                bag += quantity
        if holds != len(selected) or (tab, bag) != (v.stash[name], v.bag[name]):
            return None
        for tile in selected:
            if tile.surface == "bag":
                bag += self.counts[tile]
            else:
                tab += self.counts[tile]
        return tab, bag
