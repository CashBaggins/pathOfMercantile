"""Declared Atlas setup for the prompter. Reconstruct from the existing recorder snapshot.

A tablet copy means "track this tablet". This is a personal usage estimate, independent
of forensic proof of installation, physical slots and the historical stock projection.
"""
import json
from dataclasses import dataclass, field, replace
from datetime import datetime

from map_device import MapVisits, waystone_stats


@dataclass(frozen=True)
class Copy:
    key: tuple
    when: float
    kind: str
    name: str
    tier: int | None
    rarity: str = ""
    stats: tuple = ()
    remaining: int | None = None
    profile: str = field(default="", repr=False)
    source_tick: float = field(default=0, repr=False, compare=False)

    @property
    def order(self):
        return self.source_tick or self.when, self.when


def parsed_copy(event, scope, start, now):
    if not isinstance(event, dict) or event.get("kind") != "device_copy":
        return
    if (event.get("session"), event.get("player")) != scope:
        return
    item, uid = event.get("item"), event.get("id")
    if not isinstance(uid, str) or not uid.strip() or not isinstance(item, dict):
        return
    kind = item.get("kind")
    if kind not in ("waystone", "tablet"):
        return
    try:
        stamp = datetime.fromisoformat(event.get("utc") or event.get("at"))
        if stamp.tzinfo is None:
            return
        when = stamp.timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return
    if not start <= when <= now:
        return
    name, tier = item.get("name"), item.get("tier")
    if not isinstance(name, str) or not name.isprintable() or len(name) > 200:
        name = ""
    if kind != "waystone" or not isinstance(tier, int) or isinstance(tier, bool) or not 1 <= tier <= 99:
        tier = None
    rarity = item.get("rarity")
    if rarity not in ("Normal", "Magic", "Rare", "Unique"):
        rarity = ""
    remaining = event.get("remaining")
    if (
        kind != "tablet"
        or not isinstance(remaining, int)
        or isinstance(remaining, bool)
        or not 0 <= remaining <= 99999
    ):
        remaining = None
    tick = event.get("source_tick")
    if not isinstance(tick, (int, float)) or not start <= tick <= now:
        tick = when
    profile = item.get("key")
    return Copy(
        (*scope, uid),
        when,
        kind,
        name.strip(),
        tier,
        rarity,
        tuple(waystone_stats(item).items()),
        remaining,
        profile if isinstance(profile, str) else "",
        tick,
    )


@dataclass(frozen=True)
class Tablet:
    copy: Copy
    maps: int = 0
    carried: bool = False

    @property
    def left(self):
        n = self.copy.remaining
        return None if n is None else max(0, n - self.maps)


@dataclass(frozen=True)
class Setup:
    stone: Copy | None = None
    tablets: tuple[Tablet, ...] = ()

    def declare(self, row):
        if row.kind == "waystone":
            return replace(self, stone=row)
        # The producer hashes the normalized profile without its use counter.
        # A new read supersedes this profile only. Names alone aren't identities.
        # The three most recent distinct declarations fit the map device.
        other = [
            t
            for t in self.tablets
            if t.left != 0
            and not (row.profile and row.profile == t.copy.profile or row.key == t.copy.key)
        ]
        return replace(self, tablets=(*other[-2:], Tablet(row)))

    def entered(self):
        # A zero stays visible on the next preparation, never spent twice.
        return Setup(tablets=tuple(replace(t, maps=t.maps + 1) for t in self.tablets if t.left != 0))

    def carry(self):
        return Setup(tablets=tuple(replace(t, carried=True) for t in self.tablets if t.left != 0))


def replay(states, player, now, initial=Setup(), visits=None):
    """Fold committed traces in source order. Late delivery never moves a copy past entry.

    states contains (session ID, session start, state start, encoded trace).
    Batch collection never writes device_v1. Trust the Atlas gate at the source,
    not the panel or scene on the later tick which persists the result.
    """
    visits = visits or MapVisits()
    changes = {}
    for sid, start, tick, raw in states:
        if not isinstance(raw, str) or ('"device_v1"' not in raw and '"events"' not in raw):
            continue
        try:
            trace = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if not isinstance(trace, dict):
            continue
        logs = trace.get("events")
        if trace.get("watch") == player and isinstance(logs, list):
            for i, event in enumerate(logs):
                if isinstance(event, dict) and event.get("kind") in ("entry", "login"):
                    changes[sid, tick, i] = (tick, 0, sid, event)
        copies = trace.get("device_v1")
        if isinstance(copies, list):
            for event in copies:
                row = parsed_copy(event, (sid, player), start, now)
                if row:
                    changes[row.key] = (row.source_tick, 1, sid, row)
    setup, session = initial, None
    for _, _, sid, change in sorted(changes.values(), key=lambda c: c[:2]):
        if session is not None and session != sid:
            setup = setup.carry()
            visits.instances.clear()
        session = sid
        if isinstance(change, Copy):
            setup = setup.declare(change)
        elif change["kind"] == "login":
            setup = setup.carry()
            visits.instances.clear()
        elif (
            isinstance(change.get("area"), str)
            and isinstance(change.get("seed"), (str, int, type(None)))
            and isinstance(change.get("client_instance_id"), (str, int, type(None)))
            and visits.new_regular_map(change)
        ):
            setup = setup.entered()
    return setup


class AtlasHistory:
    """One display, one board DB. Reuse previous sessions, replay current facts on demand."""

    def __init__(self):
        self.scope = None

    def setup(self, db, source, live, player, now):
        scope = live["id"], player
        if scope != self.scope:
            # read_board has already released the recorder lock. This is its in-memory snapshot.
            prior = db.execute(
                """
                SELECT s.id,s.start,g.start,g.trace FROM gold_sessions s
                JOIN gold_states g ON g.session=s.id
                WHERE s.start < ? AND g.start < ? AND
                      (instr(g.trace,'"device_v1"') OR instr(g.trace,'"events"'))
                ORDER BY s.start,g.start
                """,
                (live["start"], live["start"]),
            )
            visits = MapVisits()
            self.initial = replay(prior, player, live["start"], visits=visits).carry()
            # Process-local IDs can recur, but returning to an old layout still costs nothing.
            visits.instances.clear()
            self.visits = visits
            self.scope = scope
        states = ((live["id"], live["start"], row["start"], row["trace"]) for row in source)
        return replay(states, player, now, self.initial, self.visits.copy())
