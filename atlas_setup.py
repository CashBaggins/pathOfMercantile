"""Declared Atlas setup for the prompter. Reconstruct from the existing recorder snapshot.

A tablet copy means "track this tablet". This is a personal usage estimate, independent
of forensic proof of installation, physical slots and the historical stock projection.
"""
import json
import re
from tablet_choices import ticket, SLOT_LIMIT
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from map_device import MapVisits, waystone_stats, DeviceReplay, _special, SIDE_AREAS
from gold_activities import activity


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

    capacity: int | None = None

    detail: str = ""

    @property
    def order(self):
        return self.source_tick or self.when, self.when


def tablet_detail(text):
    """Condense rolled values in their source order. Exclude ranges and usage prose."""
    if not isinstance(text, str):
        return ""
    mods = []
    explicit = False
    for line in text.splitlines():
        if line.startswith(("{", "--------")):
            explicit = line.startswith(("{ Prefix Modifier", "{ Suffix Modifier"))
        elif explicit and line.strip():
            line = re.sub(r"\(\d+(?:\.\d+)?-\d+(?:\.\d+)?\)", "", line.strip())
            increased = " increased " in line
            for before, after in (
                ("Map has ", ""),
                (" in Map", ""),
                (" increased chance to contain Shrines", " shrine chance"),
                (" increased Quantity of ", " "),
                (" increased ", " "),
                (" found", ""),
                ("Delirium Encounters are ", ""),
            ):
                line = line.replace(before, after)
            if increased and line[:1].isdigit() and "% " in line:
                line = "+" + line
            mods.append(line)
    return "   ·   ".join(mods)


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
    if (
        kind != "waystone"
        or not isinstance(tier, int)
        or isinstance(tier, bool)
        or not 1 <= tier <= 99
    ):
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
    capacity = None
    if kind == "waystone" and isinstance(item.get("text"), str):
        n = len(re.findall(r"(?m)^\{ (?:Prefix|Suffix) Modifier\b", item["text"]))
        if item.get("profile_redacted"):
            n = item.get("affixes", 0)
            if not isinstance(n, int) or isinstance(n, bool):
                n = 0
        if 1 <= n <= 6:
            capacity = 1 + (n >= 3) + (n >= 6)
        elif n == 0 and rarity == "Normal":
            capacity = 0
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
        capacity,
        tablet_detail(item.get("text")) if kind == "tablet" else "",
    )


@dataclass(frozen=True)
class Tablet:
    copy: Copy
    maps: int = 0
    carried: bool = False
    slot: int = 1
    gaps: int = 0

    @property
    def left(self):
        n = self.copy.remaining
        return None if n is None else max(0, n - self.maps)


@dataclass(frozen=True)
class Pending:
    row: Copy
    ticket: str
    options: tuple
    matches: tuple


@dataclass(frozen=True)
class Setup:
    stone: Copy | None = None
    tablets: tuple[Tablet, ...] = ()
    limit: int = SLOT_LIMIT
    pending: Pending | None = None
    decisions: dict = field(default_factory=dict, repr=False, compare=False)
    league: str = "conquerors-of-wraeclast"

    def __post_init__(self):
        if (
            not isinstance(self.limit, int)
            or isinstance(self.limit, bool)
            or not 1 <= self.limit <= 3
        ):
            raise ValueError("Use 1–3 configured tablet slots")

    def declare(self, row):
        if row.kind == "waystone":
            return replace(self, stone=row)
        # Freeze only the conflicted tablet projection. Answering replays all later events.
        if self.pending or any(t.copy.key == row.key for t in self.tablets):
            return self
        slots = {t.slot: t for t in self.tablets}
        matches = tuple(
            i for i, t in slots.items() if row.profile and t.copy.profile == row.profile
        )
        free = next((i for i in range(1, self.limit + 1) if i not in slots), None)
        if row.remaining == 0 and not matches:
            return self
        if len(matches) == 1:
            i = matches[0]
            # Losing a count is not evidence of a fresh charge supply.
            if row.remaining is None and slots[i].left is not None:
                return self
        elif free is not None and not matches:
            i = free
        else:
            options = [("cancel", 0)]
            if matches:
                options.extend(("refresh", s) for s in matches)
            else:
                for s in slots:
                    options.extend([("replace", s), ("already_empty", s)])
            key = ticket(self.league, row, self.tablets)
            answer = self.decisions.get(key)
            if answer not in options:
                return replace(self, pending=Pending(row, key, tuple(options), matches))
            action, i = answer
            if action == "cancel":
                return self
        if row.remaining == 0:
            slots.pop(i, None)
        else:
            slots[i] = Tablet(row, slot=i)
        return replace(self, tablets=tuple(slots[j] for j in sorted(slots)))

    def spend(self, event):
        if self.pending:
            return replace(self, stone=None), []
        cap = self.stone.capacity if self.stone else None
        active = event.get("active_slots")
        locked = set(event.get("locked_slots", ()))
        after, parts = [], []
        for t in self.tablets:
            slot = str(t.slot)
            if slot not in locked:
                if active is None and cap is None:
                    t = replace(t, gaps=t.gaps + 1)
                elif (active is not None and slot in active) or (
                    active is None and t.slot <= cap
                ):
                    t = replace(t, maps=t.maps + 1)
                    left = None if t.gaps else t.left
                    parts.append(
                        dict(
                            tablet_id=t.copy.key[-1],
                            tablet_session=t.copy.key[0],
                            name=t.copy.name,
                            slot=slot,
                            remaining=left,
                            count_basis="estimated" if left is not None else "unknown",
                            participation="observed"
                            if active is not None
                            else "probable",
                        )
                    )
            if t.left != 0:
                after.append(t)
        return replace(self, stone=None, tablets=tuple(after)), parts

    def entered(self):
        return self.spend({})[0]

    def carry(self):
        return replace(
            self,
            stone=None,
            tablets=tuple(replace(t, carried=True) for t in self.tablets),
        )


def observations(states, player, now):
    """Only recorder facts. Source order survives delayed commits and repeated rows."""
    changes = {}
    missing = set()
    for sid, start, tick, raw, *focus in states:
        if tick > now:
            continue
        if (
            isinstance(raw, str)
            and '"device_v1"' not in raw
            and '"events"' not in raw
            and ('"log":true' in raw or '"log": true' in raw)
            and focus != ["unobserved"]
        ):
            missing.discard(sid)
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) else {}
        except (ValueError, RecursionError):
            data = {}
        data = data if isinstance(data, dict) else {}
        watched = data.get("watch") == player
        if data.get("watch") and not watched and not data.get("device_v1"):
            continue
        unavailable = (
            focus == ["unobserved"] or not data.get("watch") or data.get("log") is False
        )

        def add(i, e, phase=0, t=tick, row=None):
            stamp = datetime.fromtimestamp(t, timezone.utc).isoformat()
            uid = row.key[-1] if row else i
            event = dict(e, session=sid, player=player, id=uid, at=stamp)
            # Preserve the original observation separately from its ordering clock.
            if e.get("utc"):
                event["utc"] = e["utc"]
            changes[sid, uid] = t, phase, event, row

        if unavailable and sid not in missing:
            add(f"gap/{tick}", dict(kind="gap"), 2)
        if unavailable:
            missing.add(sid)
        else:
            missing.discard(sid)
        logs = data.get("events")
        if watched and isinstance(logs, list):
            for i, e in enumerate(logs):
                if not isinstance(e, dict) or e.get("kind") not in (
                    "entry",
                    "death",
                    "login",
                ):
                    continue
                if e["kind"] == "entry" and (
                    not isinstance(e.get("area"), str)
                    or not e["area"]
                    or any(
                        not isinstance(e.get(k), (int, str, type(None)))
                        for k in ("seed", "client_instance_id")
                    )
                ):
                    continue
                add(f"log/{tick}/{i}", e)
        copies = data.get("device_v1")
        if isinstance(copies, list):
            for e in copies:
                row = parsed_copy(e, (sid, player), start, now)
                if row:
                    add(None, e, 1, row.source_tick, row)
                elif (
                    isinstance(e, dict)
                    and e.get("kind") in ("gap", "device_unresolved")
                    and e.get("session") == sid
                    and e.get("player") == player
                    and isinstance(e.get("source_tick"), (int, float))
                    and start <= e["source_tick"] <= now
                ):
                    add(f"lost/{e.get('id',tick)}", e, 2, e["source_tick"])
    for _, _, event, row in sorted(changes.values(), key=lambda c: c[:2]):
        yield event, row


def replay(
    states, player, now, initial=Setup(), visits=None, *, records=None, trail=None
):
    """One ordered fold drives the prompter, run history and private stock reader.

    records collects the v1 evidence rows. trail includes linked side visits and
    retries. Both are optional, in memory only. Replay replaces earlier results.
    """
    visits = visits or MapVisits()
    setup, session, device = initial, None, None
    for e, row in observations(states, player, now):
        sid, kind = e["session"], e["kind"]
        if sid != session:
            if device:
                device.release("unlaunched")
                setup = setup.carry()
                visits.boundary()
            device = DeviceReplay(visits)
            session = sid
        if kind == "login" or (
            device.pid and e.get("pid") and str(e["pid"]) != device.pid
        ):
            setup = setup.carry()
        if kind == "gap" and e.get("scope") != "copy":
            setup = replace(setup, stone=None)
        if row:
            # Display fields can outlive partial or older item records.
            e = dict(
                e,
                item=dict(
                    e["item"],
                    key=row.profile or row.key,
                    text=e["item"].get("text")
                    if isinstance(e["item"].get("text"), str)
                    else "",
                ),
            )
        i = len(device.rows)
        device.consume(e)
        emitted = device.rows[i:]
        if row:
            setup = setup.declare(row)
            if row.kind == "tablet" and emitted:
                slot = next(
                    (t.slot for t in setup.tablets if t.copy.key == row.key), None
                )
                emitted[0]["slot"] = str(slot) if slot else None
        if kind == "entry":
            area = e["area"]
            family = activity(area)
            use = next((x for x in emitted if x["kind"] == "use"), None)
            if family not in ("town", "hideout"):
                if use and not _special(e):
                    if not use["selection_id"]:
                        setup = replace(setup, stone=None)
                    setup, parts = setup.spend(e)
                    use["tablets"] = parts
                elif use:
                    # Device evidence can identify a quest stone without paying for tablets.
                    use["tablets"] = []
                    setup = replace(setup, stone=None)
                else:
                    setup = replace(setup, stone=None)
            if trail is not None and (area.startswith("Map") or family in SIDE_AREAS):
                trail.append(
                    dict(
                        session=sid,
                        entry=e["id"],
                        at=e["at"],
                        area=area,
                        seed=e.get("seed"),
                        instance=e.get("client_instance_id"),
                        parent=visits.parent
                        if visits.last or family in SIDE_AREAS
                        else None,
                        kind="start"
                        if use
                        else "side"
                        if family in SIDE_AREAS
                        else "return"
                        if visits.last
                        else "unresolved",
                    )
                )
        if records is not None:
            records.extend(emitted)
    return setup


class AtlasHistory:
    """One display, one board DB. Reuse previous sessions, replay current facts on demand."""

    def __init__(
        self, choices=None, limit=SLOT_LIMIT, league="conquerors-of-wraeclast"
    ):
        self.choices, self.limit, self.league = choices, limit, league
        self.scope = None
        self.pending = None

    def resolve(self, pending, action, slot):
        if self.pending != pending or not self.choices:
            raise ValueError("Stale decision")
        self.choices.save(self.league, pending, action, slot)
        self.scope = self.pending = None

    def needed(self, scope):
        return scope and (scope != self.scope or self.pending is not None)

    def setup(self, db, source, live, player, now):
        scope = live["id"], player
        if scope != self.scope:
            # read_board has already released the recorder lock. This is its in-memory snapshot.
            # Older exported fixtures omit focus. Live snapshots include it.
            fields = {r[1] for r in db.execute("PRAGMA table_info(gold_states)")}
            focus = "g.focus" if "focus" in fields else "NULL"
            prior = db.execute(
                f"""
                SELECT s.id,s.start,g.start,g.trace,{focus} FROM gold_sessions s
                JOIN gold_states g ON g.session=s.id
                WHERE s.start < ? AND g.start < ?
                ORDER BY s.start,g.start
                """,
                (live["start"], live["start"]),
            )
            visits = MapVisits()
            answers = self.choices.read(self.league, player) if self.choices else {}
            initial = Setup(limit=self.limit, league=self.league, decisions=answers)
            self.initial = replay(prior, player, live["start"], initial, visits).carry()
            # Process-local IDs can recur, but returning to an old layout still costs nothing.
            visits.boundary()
            self.visits = visits
            self.scope = scope
        states = (
            (live["id"], live["start"], row["start"], row["trace"], row.get("focus"))
            for row in source
        )
        result = replay(states, player, now, self.initial, self.visits.copy())
        self.pending = result.pending
        return result
