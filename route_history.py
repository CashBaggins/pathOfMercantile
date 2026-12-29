"""Read-only comparisons for discovery. A route identifies a search, never an order."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
import math

import desk_history as history
from execution_performance import per_million
import scan_planner as planner


def circuit(route):
    """Starting capital may rotate. Buying in the other direction is a different idea."""
    return min(route[i:] + route[:i] for i in range(len(route)))


def efficiency(gain, gold):
    return per_million(gain, gold or 0)


@dataclass(frozen=True)
class Gain:
    mark: float | None
    gold: int | None
    net: tuple
    basis: str
    confirmed: str = ""

    @property
    def rate(self):
        return efficiency(self.mark, self.gold)


@dataclass(frozen=True)
class Attempt:
    # An unlinked win retains its own alert. It cannot establish a discovery or check.
    quote: history.Idea | None
    check: history.Check | None
    result: history.Idea | None

    @property
    def source(self):
        return self.quote or self.result

    @property
    def at(self):
        return datetime.fromisoformat(self.check.stamp) if self.check else self.source.at

    @property
    def found_rate(self):
        return efficiency(self.source.quote, self.source.quoted_gold)

    @property
    def check_rate(self):
        return efficiency(self.check.quote, self.check.gold) if self.check else None

    @property
    def gain(self):
        w = self.result
        if w:
            return Gain(w.mark, w.gold, w.net, w.basis, w.confirmed)


def pool(events):
    # A missing charge must not become a free trade. Preserve raw units only if
    # they cover the same sample as both sides of the quotient.
    gains = [a.gain for a in events if a.gain.rate is not None]
    if not gains:
        return None
    if len(gains) == 1:
        return gains[0]
    net = Counter()
    if all(g.net for g in gains):
        for g in gains:
            net.update(dict(g.net))
    label = "Est. pool" if any(g.basis == "Reported" for g in gains) else "Pooled"
    return Gain(math.fsum(g.mark for g in gains), sum(g.gold for g in gains),
                tuple((n, q) for n, q in net.items() if q), label)


@dataclass(frozen=True)
class Route:
    key: tuple
    events: tuple
    covered: int

    @cached_property
    def listings(self):
        return {e.quote.identity[:2] for e in self.events if e.quote}

    @cached_property
    def checks(self):
        return tuple(e for e in self.events if e.check and e.check.status != "Unknown")

    @cached_property
    def wins(self):
        return tuple(e for e in self.events if e.result and e.result.winner)

    @cached_property
    def completed(self):
        return tuple(e for e in self.events if e.result and
                     (e.result.confirmed or e.result.basis in ("Completed", "Verified", "Reported", "Disputed")))

    @cached_property
    def verified(self):
        return tuple(e for e in self.wins if e.result.basis == "Verified" and e.result.mark is not None)

    def results(self, mode):
        if mode == "Completed":
            return self.completed
        if mode == "Verified":
            return self.verified
        return self.wins

    @cached_property
    def positive(self):
        return len(self.verified)

    @cached_property
    def pooled(self):
        return pool(self.wins)

    @cached_property
    def discovery(self):
        # Don't borrow a better size from an older scan, or a recheck from another size.
        return max((e for e in self.events if e.quote),
                   key=lambda e: (e.quote.at, e.found_rate), default=None)

    def pick(self, mode):
        if mode == "Discovery":
            return self.discovery
        if mode == "Last recheck":
            return next(iter(self.checks), None)
        return next(iter(self.results(mode)), None)


@dataclass(frozen=True)
class Row:
    route: Route
    event: Attempt
    source: history.Idea
    rate: float | None
    value: float | None
    gold: int | None
    gain: Gain | None
    at: datetime
    count: int = 0

    @classmethod
    def make(cls, route, event, mode):
        if mode == "Discovery":
            a = event.quote
            return cls(route, event, a, event.found_rate, a.quote, a.gold, event.gain, a.at)
        if mode == "Last recheck":
            c = event.check
            return cls(route, event, event.quote, event.check_rate, c.quote, c.gold, event.gain, event.at)
        a = event.result
        gain = (route.pooled or event.gain) if mode == "Pooled" else event.gain
        return cls(route, event, a, gain.rate, gain.mark, gain.gold, gain, a.at, len(route.results(mode)))

    def order(self, sort):
        if sort == "Recent":
            return self.at
        if sort in ("Wins", "Done"):
            return self.count
        if sort == "Found":
            return len(self.route.listings)
        value = self.value if sort == "Div" else self.rate
        return value if value is not None else -math.inf


def _matches(a, c, w):
    # Same direction alone is insufficient, even on the same scan.
    return (c.status == "Rechecked" and w.route == a.route and c.quote == w.quote
            and (w.quoted_gold is None or w.quoted_gold == c.gold)
            and (w.size is None or w.size == c.size))


def assemble(quotes, outcomes, coverage):
    results = {w.identity[:3]: w for w in outcomes}
    groups = defaultdict(list)
    for a in quotes:
        key = circuit(a.route)
        for c in a.earlier + (a.check,):
            linked = None
            if c:
                identity = str(c.scan), a.identity[0], c.stamp
                w = results.get(identity)
                if w and _matches(a, c, w):
                    linked = results.pop(identity)
            groups[key].append(Attempt(a, c, linked))
    routes = []
    for w in results.values():
        event = Attempt(None, None, w)
        if w.route:
            groups[circuit(w.route)].append(event)
        else:
            routes.append(Route((), (event,), 0))

    for key, rows in groups.items():
        # Count a scan once only if all cycle and Divine books were verified.
        # Funding, candidate retention and actual evaluation are distinct questions.
        books = planner.dependencies(dict(route=key, legs=[]))
        covered = sum(books <= available for available in coverage.values())
        rows.sort(key=lambda e: (e.at, e.found_rate or 0), reverse=True)
        routes.append(Route(key, tuple(rows), covered))
    return tuple(routes)


def load(profile):
    coverage = {}
    try:
        quotes, skipped = history.opportunities(profile, coverage=coverage)
    except history.INVALID:
        quotes, skipped = [], 1
    try:
        outcomes, counts = history.outcomes(profile)
    except history.INVALID:
        outcomes, counts = [], Counter({"Ledger unavailable": 1})
    counts["Skipped"] = skipped
    return assemble(quotes, outcomes, coverage), counts
