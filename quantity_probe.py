"""Experimental native stack tests. No wallet, screen, proposed totals or live training."""
import base64
from collections import defaultdict
import hashlib
import json

import cv2
import numpy as np

import currency_tab as ct
import stack_marks
from stack_stencils import STENCILS

# Only the audited, offline-built private snapshot can supply background pixels.
SNAPSHOT = "c3c0ecab59ba3eaf960c1973419c36c5798413227f5edac24e66361c5fea6f81"
# Frozen reference geometry. The diagnostic reader ID includes unrelated code.
# Validate the actual installed reader against the pack instead of listing IDs.
GEOMETRY = "2876bc58e4413cb3ab5c2dc2af89fd4b8c9e78dad81b63558c67ec08a99c94cb"
RENDER = "native-2560x1440-en-1x-v1"
MAX_BYTES = 4 * 1024 * 1024
FIXED = {xy: name for name, xy in {**ct.FIXED, **ct.TIER_SLOTS}.items()}


def _stencil(t):
    y, x = np.nonzero(t == 243)
    yy, xx = np.where(t != -1)
    return (int(y[0]), int(x[0]), int(y[-1]), int(x[-1]), yy, xx, t[yy, xx],
            t.shape[1]-2, t.shape[0]-2)


_TABLE = {digit: _stencil(t) for digit, t in STENCILS.items()}


def glyphs(tile, tolerance=2):
    """Require every painted channel including the outline. Ignore unpainted pixels."""
    band = tile[:28, :65]
    grey = cv2.inRange(band, (243-tolerance,)*3, (243+tolerance,)*3)
    rows, cols = np.where(grey)
    found = []
    if not len(rows):
        return found
    for digit, (j, i, k, l, yy, xx, levels, w, h) in _TABLE.items():
        y, x = rows-j, cols-i
        keep = (x >= 0) & (x+w+1 < 65) & (y >= 0) & (y <= 10) & (y+h+1 < 28)
        y, x = y[keep], x[keep]
        valid = grey[y+k, x+l] != 0
        # An overlay or pathological texture must not monopolize the worker.
        if valid.sum() > 32:
            return []
        for u, v in zip(y[valid], x[valid]):
            if np.max(np.abs(band[yy+u, xx+v] - levels[:, None])) <= tolerance:
                found.append((int(v)+1, int(u)+1, w, h, digit))
    return sorted(found)


def number(tile, marks):
    if not marks:
        return None, "incomplete"
    if not 4 <= marks[0][0] <= 11 or marks[0][-1] == "0":
        return None, "origin"
    end = 0
    for x, y, width, _, _ in marks:
        if end and not 0 <= x-end <= 4:
            return None, "spacing"
        if abs(y-marks[0][1]) > 3:
            return None, "baseline"
        end = x + width
    if end > 58 or ct.covered_suffix(tile, end) or ct.trailing_outline(tile, end):
        return None, "covered or clipped"
    strip = tile[3:26, end+1:64]
    black = cv2.inRange(strip, (0,)*3, (4,)*3)
    if np.any(cv2.dilate(black, np.ones((3, 3), np.uint8)) &
              cv2.inRange(strip, (240,)*3, (246,)*3)):
        return None, "outline residue"
    for x, y, part in ct.ink_regions(tile):
        if x >= end and (stack_marks.k_shape(part) or (x < end+6 and ct.outline(tile, x, y, part) > .60)):
            return None, "suffix fragment"
    if any(stack_marks._baseline_dot(tile, a[0]+a[2], b[0]) for a, b in zip(marks, marks[1:])):
        return None, "decimal"
    return int("".join(m[-1] for m in marks)), "complete"


def _key(tile, surface, layout, name):
    return (RENDER, surface, layout, name, stack_marks.TIERS.get(name, (name, 1))[1],
            hashlib.sha256(tile[28:63, 5:65].tobytes()).digest())


def _vacancy_key(surface, layout, xy):
    if surface == "tab" and xy in FIXED:
        kind = FIXED[xy]
    elif surface == "tab" and xy in ct.FLEX:
        kind = "flex"
    elif surface == "bag" and xy in ct.BAG:
        kind = "bag"
    else:
        return None
    return RENDER, surface, layout, kind, xy


class References:
    def __init__(self):
        self.strips = defaultdict(list)
        self.empty = {}
        self.size = 0
        self.digest = None

    @classmethod
    def load(cls, path, reader):
        with path.open("rb") as f:
            raw = f.read(6 * 1024 * 1024 + 1)
        if hashlib.sha256(raw).hexdigest() != SNAPSHOT:
            raise ValueError("Unverified snapshot")
        doc = json.loads(raw)
        import currency_validation
        geometry = (sorted(FIXED.items()), sorted(ct.BAG), sorted(ct.FLEX),
                    ct.TAB, ct.PACK, ct.ANCHORS)
        if (not reader or reader != currency_validation.revision()
                or doc["render"] != RENDER
                or hashlib.sha256(repr(geometry).encode()).hexdigest() != GEOMETRY):
            raise ValueError("Calibration drift: reader or native geometry")
        # Run once on the detached study worker. Never touch a live Reader,
        # inspect either evaluation cohort, or authorize unpinned controls.
        replay = ct.Reader()
        refs = cls()
        for row in doc["reviewed"]:
            rgb = base64.b64decode(row["rgb"], validate=True)
            if hashlib.sha256(rgb).hexdigest() != row["id"]:
                raise ValueError("Damaged reference")
            tile = np.frombuffer(rgb, np.uint8).reshape(68, 68, 3)
            xy = tuple(row["xy"])
            result = replay.read_slot(tile, xy, FIXED.get(xy), bag=row["surface"] == "bag")
            if result[:3] != (row["item"], row["quantity"], None):
                raise ValueError("Calibration drift: reviewed control " + row["id"][:12])
            refs._add(tile, row["surface"], row["layout"], tuple(row["xy"]),
                      row["item"], row["quantity"], row["id"])
        refs.digest = SNAPSHOT
        return refs

    def _add(self, tile, surface, layout, xy, name, value, ref):
        """Construction only. A bad or over-budget frozen snapshot fails closed."""
        key = _vacancy_key(surface, layout, xy)
        if not key or layout not in ((1,) if surface == "bag" else (1, 2)):
            raise ValueError("Wrong calibration geometry")
        if value == 0 and name is None:
            if key in self.empty:
                raise ValueError("Duplicate vacancy")
            core = tile[4:64, 4:64].copy()
            self.empty[key] = (ref, core)
            self.size += core.nbytes
        else:
            marks = glyphs(tile, 0)
            if not name or not value or number(tile, marks)[0] != value:
                raise ValueError("Incomplete reference")
            start = marks[-1][0]+marks[-1][2]+2
            group = self.strips[_key(tile, surface, layout, name)]
            if start > 52 or len(group) >= 4 or any(r[0] == value for r in group):
                raise ValueError("Invalid reference support")
            top = tile[:28, :65].copy()
            exposed = np.ones(top.shape[:2], bool)
            for x, y, w, h, _ in marks:
                exposed[y-1:y+h+1, x-1:x+w+1] = False
            for _, s, other, _, _ in group:
                offset = max(start, s)
                if cv2.norm(top[:, offset:], other[:, offset:], cv2.NORM_INF) > 2:
                    raise ValueError("Inconsistent reference overlap")
            group.append((value, start, top, ref, exposed))
            self.size += top.nbytes + exposed.nbytes
        if self.size > MAX_BYTES:
            raise ValueError("Calibration limit")

    def vacancy(self, tile, surface, layout, xy):
        entry = self.empty.get(_vacancy_key(surface, layout, xy))
        core = tile[4:64, 4:64]
        if not entry or not 16 <= core.max() <= (160 if xy in ct.TIER_SLOTS.values() else 135):
            return None
        delta = cv2.absdiff(core, entry[1])
        if delta.max() <= 1 and np.count_nonzero(delta) <= 48 and not glyphs(tile):
            return entry[0]

    def verify(self, tile, surface, layout, name, marks, value):
        refs = self.strips.get(_key(tile, surface, layout, name), ())
        ids = [r[3] for r in refs]
        if len(refs) < 2:
            return "insufficient references", ids
        stop = marks[-1][0]+marks[-1][2]+2
        if stop+15 > 65 or not any(s <= stop and n != value for n, s, *_ in refs):
            return "blind suffix", ids
        for _, s, pixels, _, _ in refs:
            left = max(s, stop)
            if cv2.norm(tile[:28, left:65], pixels[:, left:], cv2.NORM_INF) > 2:
                return "suffix conflict", ids
        # Check ALL bright neutral residue, even a reflection joined to a stroke.
        top = tile[:28, :65]
        ink = cv2.inRange(top, (240,)*3, (255,)*3)
        ink[cv2.subtract(top.max(axis=2), top.min(axis=2)) > 4] = 0
        for x, y, w, h, d in marks:
            ink[y-1:y+h+1, x-1:x+w+1][STENCILS[d] != -1] = 0
        yy, xx = np.where(ink)
        if len(xx) and not any(exposed[yy, xx].all() and np.array_equal(top[yy, xx], bg[yy, xx])
                               for _, _, bg, _, exposed in refs):
            return "unexplained ink", ids
        return "supported", ids


def evaluate(refs, tile, surface, layout, xy, baseline):
    """Never infer an item from a fixed position or a quantity. Return diagnostics only."""
    name, value, reason, score = baseline
    result = dict(identity=None, tier=None, vacancy=None, quantity=None, refs=[], marks=[],
                  candidate=None, status="uncertain", suffix="untested", obstruction="untested")
    if tile.shape != (68, 68, 3) or tile.dtype != np.uint8:
        return dict(result, obstruction="unsupported")
    if reason == "unverified vacancy" or (value == 0 and not reason and not name):
        proof = refs.vacancy(tile, surface, layout, xy) if score is None else None
        if proof:
            result.update(vacancy=True, candidate=0, refs=[proof],
                          status="agreement" if value == 0 else "alternative")
        return result
    if (not name or reason not in (None, "digits") or not value and not reason
            or score is None or not .89 <= score <= 1.00001
            or surface == "tab" and xy in FIXED and name != FIXED[xy]):
        return dict(result, obstruction=reason or "identity")
    result.update(identity=name, vacancy=False)
    base, tier = stack_marks.TIERS.get(name, (name, 1))
    ambiguous = False
    if base in stack_marks.FAMILIES:
        badge = stack_marks.badge(tile)
        result["badge"] = badge
        if badge != tier:
            return dict(result, obstruction="badge conflict")
        # A missing bag badge cannot prove tier I. A hidden stem can turn III
        # into II. Keep the numeric evidence but exclude both from full checks.
        ambiguous = not (surface == "tab" and xy in FIXED) and tier < 3
    result["tier"] = "unproven" if ambiguous else tier
    marks = glyphs(tile)
    n, why = number(tile, marks)
    result.update(marks=marks, quantity=n, obstruction=why)
    if n is None:
        return result
    if n > (stack_marks.LIMITS.get(name, 0) if surface == "bag" else 5000):
        return dict(result, obstruction="cap")
    why, ids = refs.verify(tile, surface, layout, name, marks, n)
    result.update(suffix=why, refs=ids)
    if value is not None and value != n:
        result["status"] = "conflict"
    elif why == "supported":
        result.update(candidate=n, status="quantity only" if ambiguous else
                      "agreement" if n == value else "alternative")
    return result
