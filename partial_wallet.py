"""Offline, one-way shadow of paired wallet checks. No accounting or I/O here."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import isfinite
from typing import Mapping


@dataclass(frozen=True)
class Slot:
    key: str
    bag: bool
    fixed: str | None = None  # only for genuinely locked sockets


@dataclass(frozen=True)
class Grid:
    panel: str
    layout: int
    slots: tuple[Slot, ...]


@dataclass(frozen=True)
class Cell:
    capture: str
    key: str
    kind: str  # stack, empty, excluded, quantity, ambiguous, missing
    item: str | None = None
    count: int | None = None
    reason: str = ""
    icon_score: float | None = None
    evidence: str = ""
    # Only an independently exhaustive set may narrow an ambiguous identity.
    candidates: tuple[str, ...] = ()
    exhaustive: bool = False


@dataclass(frozen=True)
class Poll:
    league: str
    session: str
    character: str
    scanner: str
    calibration: str
    revision: str  # immutable ownership/seed revision, not a price timestamp
    panel: str
    layout: int
    seq: int
    utc_ms: int
    mono_ms: int
    cells: tuple[Cell, ...]
    guarded: bool = False
    veto: str = ""  # preserve whole-check vetoes from the authoritative reader

    @property
    def capture(self):
        return f"{self.scanner}/{self.seq}"

    @property
    def scope(self):
        return dict(
            session=self.session,
            character=self.character,
            scanner=self.scanner,
            calibration=self.calibration,
            revision=self.revision,
            panel=self.panel,
            layout=self.layout,
        )


@dataclass(frozen=True)
class Confirmed:
    total: int
    at_ms: int | None  # a pinned or manual seed may lack a confirmation time
    bag: int | None
    character: str
    session: str


@dataclass(frozen=True)
class Decision:
    visible_minimum: int | None
    previous: Confirmed | None
    retained: Confirmed | None
    status: str  # stale, first_seen, rebase, refreshed, redistributed, changed
    reasons: tuple[str, ...]
    captures: tuple[str, ...]
    stacks: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Receipt:
    # References immutable input polls. No executable amounts or balance writer.
    scope: dict[str, str | int]
    league: str
    capture: str
    utc_ms: int
    kind: str
    items: dict[str, Decision]
    last_full_ms: int | None
    guard: str
    schema: str = "partial-wallet-shadow/v1"
    spendable: bool = False
    bookable: bool = False


def _integer(value, minimum=0):
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _evidence(slots, poll):
    """Index once per poll. Missing rows are explicit holes in a *trusted* grid."""
    seen, reasons, stacks = set(), defaultdict(list), defaultdict(list)
    bag = defaultdict(int)
    stored = set()
    for c in poll.cells:
        if c.capture != poll.capture or c.key in seen or c.key not in slots:
            raise ValueError("mixed, duplicate or foreign cell")
        seen.add(c.key)
        slot = slots[c.key]
        if c.icon_score is not None and (
            type(c.icon_score) not in (float, int) or not isfinite(c.icon_score)
        ):
            raise ValueError("nonfinite score")
        if c.kind == "empty" and c.item is None and _integer(c.count) and c.count == 0 and not c.reason:
            continue
        if (
            c.kind == "excluded"
            and c.evidence
            and slot.bag
            and c.item is None
            and c.count is None
            and not c.reason
        ):
            continue  # affirmative evidence of non-currency, never absence of OCR
        if c.kind in ("stack", "quantity") and c.item and c.item == (slot.fixed or c.item):
            if not slot.bag:
                stored.add(c.item)
            if c.kind == "stack" and _integer(c.count, 1) and not c.reason:
                stacks[c.item].append((slot.key, c.count))
                if slot.bag:
                    bag[c.item] += c.count
            else:
                reasons[c.item].append(f"{c.key}: {c.reason or 'quantity'}")
            continue
        if c.kind in ("missing", "ambiguous") and c.item is None and c.count is None:
            names = (slot.fixed,) if slot.fixed else (None,)
            if (
                c.kind == "ambiguous"
                and c.exhaustive is True
                and c.candidates
                and c.evidence
                and isinstance(c.candidates, (list, tuple))
                and all(isinstance(n, str) and n for n in c.candidates)
            ):
                names = c.candidates
                if slot.fixed and slot.fixed not in names:
                    raise ValueError("inconsistent socket identity")
                if not slot.bag:
                    stored.update(names)
            for name in names:
                reasons[name].append(f"{c.key}: {c.reason or c.kind}")
            continue
        raise ValueError("invalid or conflicting cell")
    for key in sorted(slots.keys() - seen):
        reasons[slots[key].fixed].append(f"{key}: missing")
    return stacks, bag, reasons, stored


class Shadow:
    """One ordered replay for one immutable wallet revision, including scanner reloads.

    owners is the explicitly assessed perimeter, including deferred items.
    A sole owner is a coverage assertion, never inferred from a visible icon.
    """

    def __init__(
        self,
        league: str,
        revision: str,
        grids: tuple[Grid, ...],
        owners: Mapping[str, str | None],
        *,
        seed: Mapping[str, Confirmed] | None = None,
        blocked: Mapping[str, str] | None = None,
        last_full_ms=None,
        observation_policy="paired-evidence/v2",
    ):
        if observation_policy not in ("legacy/v1", "paired-evidence/v2"):
            raise ValueError("unknown observation policy")
        self.legacy = observation_policy == "legacy/v1"
        self.league, self.revision = league, revision
        self.grids = {}
        for grid in grids:
            slots = {s.key: s for s in grid.slots}
            key = (grid.panel, grid.layout)
            if (
                len(slots) != len(grid.slots)
                or key in self.grids
                or {s.bag for s in slots.values()} != {True, False}
                or any(s.bag and s.fixed for s in slots.values())
            ):
                raise ValueError("invalid paired manifest")
            self.grids[key] = slots
        self.owners = dict(owners)
        self.blocked = dict(blocked or {})
        self.confirmed = dict(seed or {})
        if not league or not revision or not owners or not self.confirmed.keys() <= owners.keys():
            raise ValueError("incomplete wallet scope")
        for old in self.confirmed.values():
            if (
                not _integer(old.total)
                or old.at_ms is not None
                and not _integer(old.at_ms)
                or old.bag is not None
                and (not _integer(old.bag) or old.bag > old.total)
            ):
                raise ValueError("invalid seed")
        self.full = last_full_ms
        self.watermark = max([self.full or 0, *(v.at_ms or 0 for v in self.confirmed.values())])
        self.previous = None
        self.scanners = set()
        self.streaks = {}
        self.disappeared = set()
        self.rebase = set()

    def _gap(self, p, reason):
        self.streaks.clear()
        self.rebase.update(self.owners)
        items = {
            n: Decision(None, self.confirmed.get(n), self.confirmed.get(n), "stale", (reason,), (), ())
            for n in self.owners
        }
        return Receipt(p.scope, self.league, p.capture, p.utc_ms, "gap", items, self.full, reason)

    def observe(self, p: Poll) -> Receipt:
        last = self.previous
        if (
            p.league != self.league
            or p.revision != self.revision
            or not all(p.scope.values())
            or not _integer(p.layout, 1)
            or not all(_integer(x) for x in (p.seq, p.utc_ms, p.mono_ms))
            or p.utc_ms <= self.watermark
        ):
            return self._gap(p, "scope, revision or clock")
        if last and p.scanner == last.scanner:
            if p.seq <= last.seq or p.mono_ms <= last.mono_ms:
                return self._gap(p, "reordered poll")
        elif p.scanner in self.scanners:
            return self._gap(p, "retired scanner")
        if (
            not last
            or last.scope != p.scope
            or last.seq + 1 != p.seq
            or p.mono_ms - last.mono_ms > 1500
            or p.utc_ms - last.utc_ms > 1500
        ):
            self.streaks.clear()
            if last:
                self.rebase.update(self.owners)
        self.scanners.add(p.scanner)
        self.previous, self.watermark = p, p.utc_ms
        slots = self.grids.get((p.panel, p.layout))
        if p.guarded is not True or not slots:
            return self._gap(p, "unverified pair")
        try:
            stacks, bag, reasons, stored = _evidence(slots, p)
        except ValueError as exc:
            return self._gap(p, str(exc))

        # Discovering a stash stack outside its certified scope invalidates
        # exclusivity for this revision. A subsequent blank cannot restore it.
        for n in stored:
            if n in self.owners and self.owners[n] != p.panel:
                self.blocked.setdefault(n, "other storage observed")
        if p.veto:
            return self._gap(p, p.veto)
        for n, owner in self.owners.items():
            if owner != p.panel:
                reasons[n].append("hidden or non-exclusive owner")
            if n in self.blocked:
                reasons[n].append(self.blocked[n])
            if p.panel in ("ritual", "runes"):
                reasons[n].append("positive-only page")

        ready, evidence = {}, {}
        wildcard = reasons[None]
        for n in self.owners:
            rows = tuple(sorted(stacks.get(n, ())))
            total = sum(q for _, q in rows)
            evidence[n] = (rows, total)
            if wildcard or reasons[n]:
                self.streaks.pop(n, None)
                self.rebase.add(n)
                continue
            prior_rows, ids = self.streaks.get(n, (None, ()))
            ids = (*ids[-2:], p.capture) if rows == prior_rows else (p.capture,)
            self.streaks[n] = (rows, ids)
            if len(ids) < 3:
                reasons[n].append("awaiting repeats")
                continue
            # New studies use the same currency-specific proof for increases,
            # decreases and zero. Keep the old policy for exact journal replay.
            if not self.legacy:
                ready[n] = Confirmed(total, p.utc_ms, bag[n], p.character, p.session)
                continue
            old = self.confirmed.get(n)
            if total:
                self.disappeared.discard(n)
            if old and total < old.total:
                # Stricter than the legacy prefix guard. Even a clean drop
                # may be a cross-page transfer or clipped number.
                if not total:
                    self.disappeared.add(n)
                self.rebase.add(n)
                reasons[n].append("decrease needs review")
            elif not total and not old:
                reasons[n].append("no prior holding")
            else:
                ready[n] = Confirmed(total, p.utc_ms, bag[n], p.character, p.session)

        guard = ""
        if self.legacy and len(self.disappeared) >= 3:
            guard = "multiple disappearances"
        elif self.legacy and not stacks:
            guard = "empty or unreadable pair"
        if guard:
            ready.clear()
            self.streaks.clear()
            self.rebase.update(self.owners)

        items = {}
        for n, (rows, total) in evidence.items():
            old, new = self.confirmed.get(n), ready.get(n)
            errors = (*wildcard, *reasons[n]) + ((guard,) if guard else ())
            if not new:
                status = "stale"
            elif old is None:
                status = "first_seen"
            elif (
                n in self.rebase
                or (old.session, old.character) != (p.session, p.character)
                or old.bag is None
                or old.at_ms is None
            ):
                status = "rebase"
            elif new.total != old.total:
                status = "changed"  # unclassified, never a gain
            elif new.bag != old.bag:
                status = "redistributed"
            else:
                status = "refreshed"
            minimum = total if rows or new else None
            ids = self.streaks.get(n, (None, ()))[1]
            items[n] = Decision(minimum, old, new or old, status, errors, ids, rows)
        self.confirmed.update(ready)
        self.rebase.difference_update(ready)
        kind = "partial" if ready else "held"
        if (
            len(ready) == len(self.owners)
            and not any(reasons.values())
            and stacks.keys() <= self.owners.keys()
        ):
            kind = "full"
            self.full = p.utc_ms
        return Receipt(p.scope, self.league, p.capture, p.utc_ms, kind, items, self.full, guard)
