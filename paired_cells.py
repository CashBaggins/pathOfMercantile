"""Opt-in, one-way paired-cells/v1 adapter. No wallet, journal or screen loop.

Use PairedSource *instead of* ScreenSource in a coordinated shadow run. Finish
once after the normal sync.observe, including an explicit gap on skipped ticks.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import blake2b, sha256
import json
from pathlib import Path
import time

import numpy as np

import currency_tab as ct
import dedicated_tabs as tabs
import inventory_evidence


SHARED = json.loads(Path(__file__).with_name("currency_catalog_exceptions.json")
                    .read_text(encoding="utf8"))["shared_art"]
LOCKED = {pos: name for name, pos in {**ct.FIXED, **ct.TIER_SLOTS}.items()}
CURRENCY = {**LOCKED, **dict.fromkeys(ct.FLEX)}
BAG = {pos: i for i, pos in enumerate(ct.BAG)}


@dataclass(frozen=True)
class Scope:
    league: str
    session: str
    character: str
    scanner: str
    calibration: str
    revision: str

    def __post_init__(self):
        if any(not isinstance(s, str) or not s.strip() or len(s) > 160 for s in vars(self).values()):
            raise ValueError("require explicit paired context")


@dataclass(frozen=True)
class Packet:
    capture: str
    data: bytes


def storage(panel, layout):
    if panel == "currency" and layout in (1, 2):
        return CURRENCY
    if panel == "essence" and layout == 2:
        return tabs.EXPANDED
    if layout == 1 and panel in tabs.SLOTS:
        return tabs.SLOTS[panel]
    raise ValueError("unsupported layout")


def _role(panel, pos, fixed):
    if panel == "bag":
        return "carried"
    if fixed:
        return "locked"
    if panel == "currency":
        return "flex"
    if panel == "essence":
        return "misc" if pos in tabs.OVERFLOW else "unmapped"
    return "positive-only"


def _decision(result, fixed):
    name, count, issue, score = result
    if name in SHARED:
        # This is a catalog family, not a proof that no other identity is
        # possible. Keep every alias advisory in a free socket.
        return dict(kind="ambiguous", reason="shared artwork", candidates=[name, *SHARED[name]])
    if fixed and name and name != fixed:
        raise ValueError("contradictory locked cell")
    if not issue and isinstance(count, int) and not isinstance(count, bool):
        if count == 0 and name is None:
            return dict(kind="empty", count=0)
        if count > 0 and name:
            return dict(kind="stack", item=name, count=count)
    # read_slot also echoes the expected name on identity failures in fixed
    # slots. Only quantity-stage failures positively identify the currency.
    if name and (issue in ("digits", "over limit")
                 or (issue or "").startswith(("over limit ", "abbreviated ", "decimal "))):
        return dict(kind="quantity", item=name, reason=issue)
    decision = dict(kind="ambiguous", reason=issue or "unclassified")
    if fixed:
        decision.update(candidates=[fixed], exhaustive=True)
    elif name:
        decision["candidates"] = [name]
    return decision


def _key(panel, pos):
    return f"{panel}/{pos[0]}/{pos[1]}"


class _Frame:
    """Transient references to this pair only. Never pair across polls."""

    def __init__(self, empty_proofs):
        self.empty_proofs = empty_proofs
        self.cells = {}
        self.eligible = {}
        self.layout = None
        self.reading = None
        self.error = ""
        self.utc_ms = time.time_ns() // 1_000_000
        self.mono_ms = time.monotonic_ns() // 1_000_000

    def add(self, panel, pos, fixed, tile, result, cache, stamp=None):
        key = _key(panel, pos)
        if key in self.cells or tile.shape != (68, 68, 3) or tile.dtype != "uint8":
            raise ValueError("invalid cell")
        if stamp is None:
            stamp = sha256(np.ascontiguousarray(tile)).hexdigest()[:32]
        role = _role(panel, pos, fixed)
        cell = _decision(result, fixed)
        if result[3] is not None:
            cell["icon_score"] = float(result[3])
        if panel == "bag":
            if cell["kind"] == "empty":
                # The stock bag's zero includes reviewed *interior gear*.
                # Only genuine empty-background proofs can attest to vacancy.
                core = self.empty_proofs.get(stamp)
                if core is None:
                    core = blake2b(np.ascontiguousarray(tile[4:64, 4:64]), digest_size=16).hexdigest()
                    if len(self.empty_proofs) < 128:
                        self.empty_proofs[stamp] = core
                if core not in ct.VACANCIES["bag"]:
                    if core not in ct.VACANCIES["gear"]:
                        raise ValueError("unproven bag vacancy")
                    cell = dict(kind="ambiguous", reason="gear interior")
                    self.eligible[BAG[pos]] = tile
            elif result[:3] == (None, None, None):
                self.eligible[BAG[pos]] = tile
        self.cells[key] = dict(key=key, evidence=f"rgb:{stamp}/{role}/{cache}", **cell)

    def dedicated(self, reader, tab, earlier):
        # Dedicated scan stores the unprojected result even for a zero, an
        # ignored cell or a cached failure. Require equality to THIS tile.
        panel = self.reading.panel
        self.layout = self.reading.layout
        for pos, fixed in storage(panel, self.layout).items():
            x, y = pos
            tile = ct.crop(tab, (x, y, x + 68, y + 68), ct.TAB)
            key = panel, self.layout, pos
            entry = reader.dedicated_cache[key]
            stamp, result = entry
            if stamp != tabs._stamp(tile):
                raise ValueError("stale dedicated tile")
            cache = "slot-hit" if earlier.get(key) is entry else "slot-new"
            self.add(panel, pos, fixed, tile, result, cache, stamp)

    def manifest(self, capture, objects):
        panel = self.reading.panel
        keys = [_key(panel, p) for p in storage(panel, self.layout)]
        keys.extend(_key("bag", p) for p in ct.BAG)
        expected = set(keys)
        if len(expected) != len(keys) or self.cells.keys() - expected:
            raise ValueError("inconsistent manifest")
        for key in expected - self.cells.keys():
            self.cells[key] = dict(key=key, kind="missing", reason="no original result")
        if objects is not None:
            for i, proof in objects.classify(self.eligible).items():
                c = self.cells[_key("bag", ct.BAG[i])]
                if i not in self.eligible or c["reason"] not in ("gear interior", "unclassified"):
                    raise ValueError("conflicting proof")
                c.pop("reason")
                c["kind"] = "excluded"
                c["evidence"] += (f"/object:{proof.reference}:{proof.label}:{proof.origin}:"
                                  f"{proof.width}x{proof.height}:{proof.score:.5f}")
        return [dict(capture=capture, **self.cells[key]) for key in keys]


class TappedReader(inventory_evidence.Reader):
    """Observe the original pre-counter decisions. No hook in read_bag."""

    frame = None
    _pair = None
    _leaders = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._advisory = {}

    def _rank_icons(self, region, expected, tier, bag):
        result = super()._rank_icons(region, expected, tier, bag)
        # The ordinary scorer can reject a strong leader because of a tie
        # or a missing tier. Preserve leads, never make them exhaustive.
        if self._leaders is not None and result[0] and result[1] >= .89:
            self._leaders.add(result[0])
        return result

    def read(self, tab, pack, *, evidence=None, at=None):
        frame = self.frame
        if frame is None:
            return super().read(tab, pack, evidence=evidence, at=at)
        earlier = self.dedicated_cache.copy()
        self._pair = frame
        try:
            reading = super().read(tab, pack, evidence=evidence, at=at)
        finally:
            self._pair = None
        if reading is not None:
            try:
                if frame.reading is not None or not at:
                    raise ValueError("unpaired frame")
                timestamp = datetime.fromisoformat(at)
                if timestamp.tzinfo is None:
                    raise ValueError("naive capture time")
                frame.utc_ms = int(timestamp.timestamp() * 1000)
                frame.reading = reading
                if reading.panel != "currency":
                    frame.dedicated(self, tab, earlier)
            except Exception as error:
                frame.error = f"paired frame: {type(error).__name__}"
        return reading

    def _scan(self, pack, tab=None, **kwargs):
        if self._pair is not None and tab is not None:
            # Reading.layout defaults to 1 for both Currency artworks.
            self._pair.layout = kwargs.get("tab_layout", 1)
        return super()._scan(pack, tab, **kwargs)

    def read_slot(self, tile, position, fixed, *, bag):
        frame = self._pair
        if frame is None or frame.error:
            return super().read_slot(tile, position, fixed, bag=bag)
        previous = self._matches.get(position)
        vacancy = self._vacant.get((position, fixed, bag))
        self._leaders = set()
        try:
            result = super().read_slot(tile, position, fixed, bag=bag)
            leaders = self._leaders
        finally:
            self._leaders = None
        try:
            if result[2] == "obscured":
                cache = "obscured"
            elif result[1] == 0 or result[2] == "unverified vacancy":
                hit = self._vacant.get((position, fixed, bag)) is vacancy
                cache = "vacancy-hit" if hit else "vacancy-new"
            else:
                cache = "icon-hit" if previous is self._matches.get(position) else "icon-new"
            panel = "bag" if bag else "currency"
            frame.add(panel, position, fixed, tile, result, cache)
            if result[2] == "icon" and not fixed:
                entry = self._matches.get(position)
                if entry is not previous:
                    names = set(leaders)
                    names.update(name for name, (base, _) in ct.stack_marks.TIERS.items()
                                 if base in leaders)
                    self._advisory[position] = entry, sorted(names)
                saved, candidates = self._advisory.get(position, (None, []))
                if entry is not None and saved is entry and candidates:
                    frame.cells[_key(panel, position)]["candidates"] = candidates
        except Exception as error:
            frame.error = f"paired cell: {type(error).__name__}"
        return result


def _veto(sync, reading, streak):
    if sync.previous != reading or sync.matches < 1:
        return "whole check unavailable"
    if not sync.automatic:
        return "manual review"
    if sync.matches < 3:
        return "whole check not stable" if streak >= 2 else ""
    if sync.handled != reading or not sync.audit:
        return "missing whole check"
    warnings = sync.audit.get("warnings", ())
    if any(message not in reading.warnings for message in warnings):
        return "whole-check safeguard"
    if sync.pending and (not warnings or sync.prior_manual):
        return "manual review"
    if not sync.pending and (warnings or not sync.checked):
        return "reviewed or unconfirmed"
    return ""


class Producer:
    """Single polling thread. Own one per immutable scanner/plan scope."""

    def __init__(self, scope: Scope, objects=None):
        self.scope = scope
        self.objects = objects
        self.empty_proofs = {}
        self.seq = 0
        self.streak = 0
        self.current = None
        self.last_pair = None

    def revise(self, scope: Scope):
        """Between polls only. A plan roll must not reuse scanner sequence IDs."""
        if self.current is not None or scope.scanner != self.scope.scanner:
            raise ValueError("finish the poll or start a distinct scanner")
        self.scope = scope
        self.last_pair = None
        self.streak = 0

    def _begin(self):
        # Abandoning a previous attempt leaves a visible sequence hole.
        self.seq += 1
        self.current = _Frame(self.empty_proofs)
        return self.current

    def event(self, reading, sync, *, interrupted="", veto=""):
        """Journal one gap at loss of a pair. Skip idle ticks until the next pair."""
        if self.last_pair is None and (reading is None or interrupted):
            self.current = None
            self.streak = 0
            return None
        return self.finish(reading, sync, interrupted=interrupted, veto=veto)

    def finish(self, reading, sync, *, interrupted="", veto=""):
        """After observe. On skipped ticks call finish(None, sync, interrupted=...)."""
        frame = self.current or self._begin()
        self.current = None
        capture = f"{self.scope.scanner}/{self.seq}"
        base = dict(schema="paired-cells/v1", **asdict(self.scope), seq=self.seq,
                    utc_ms=frame.utc_ms, mono_ms=frame.mono_ms)
        failure = interrupted or frame.error
        if not failure and reading is not None and reading is frame.reading:
            try:
                cells = frame.manifest(capture, self.objects)
                missing = any(c["kind"] == "missing" for c in cells)
                obscured = any(c.get("reason") == "obscured" for c in cells)
                if missing or obscured:
                    veto = veto or ("missing result" if missing else "obscured pair")
                veto = veto or _veto(sync, reading, self.streak)
                if not isinstance(veto, str):
                    raise ValueError("invalid veto")
                data = _encode(dict(base, guarded=not (missing or obscured),
                                    panel=reading.panel, layout=frame.layout,
                                    cells=cells, veto=veto[:160]))
                self.last_pair = reading.panel, frame.layout
                self.streak = 0 if veto else self.streak + 1
                return Packet(capture, data)
            except Exception as error:
                failure = f"paired manifest: {type(error).__name__}"
        self.streak = 0
        # For an interruption these fields identify the stream being broken,
        # not a current observation. There are no cells and no pair assertion.
        panel, layout = self.last_pair or ("unknown", 1)
        if frame.reading is not None and frame.layout:
            panel, layout = frame.reading.panel, frame.layout
        self.last_pair = None
        return Packet(capture, _encode(dict(base, guarded=False, panel=panel, layout=layout,
                                             cells=[], veto=str(failure or "no guarded pair")[:160])))


def _encode(payload):
    encoded = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > 192 * 1024:
        raise ValueError("paired packet too large")
    return encoded


class PairedSource(ct.ScreenSource):
    """Optional drop-in construction. No additional poll, window or screen grab."""

    def __init__(self, producer, evidence=None):
        import mss
        self.producer = producer
        self.evidence = evidence
        self.reader = TappedReader()
        self.screen = mss.mss()
        self.status = "Watching"
        self.bag = None

    def poll(self):
        frame = self.producer._begin()
        self.reader.frame = frame
        try:
            result = super().poll()
            if result is None:
                frame.error = frame.error or self.status
            return result
        except Exception:
            frame.error = "poll interrupted"
            raise
        finally:
            self.reader.frame = None
