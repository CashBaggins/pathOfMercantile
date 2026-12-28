"""Offline, deterministic device evidence projection. No capture or persistence.

Feed project() ordered observations with stable id, at (ISO with offset),
session, player and kind. Pass gameplay_log entries through unchanged apart
from that envelope. device_copy() is the boundary for deliberate copies.
A result replaces the previous projection, never an incremental stock delta.
"""
from datetime import datetime
from hashlib import sha256
import re

from gold_activities import activity


def _item(text):
    if not isinstance(text, str) or len(text) > 16000:
        return
    lines = text.strip().lstrip("\ufeff").splitlines()
    if "--------" not in lines or lines.index("--------") not in (3, 4) or lines[-1] == "--------":
        return
    category = re.fullmatch(r"Item Class: (Waystones?|(?:Precursor )?Tablets?)", lines[0])
    rarity = re.fullmatch(r"Rarity: (Normal|Magic|Rare|Unique)", lines[1])
    if not category or not rarity or any(s.startswith("Item Class:") for s in lines[2:]):
        return
    title = lines[2:lines.index("--------")]
    if not all(t.strip() and len(t) <= 200 for t in title):
        return
    way = category[1].startswith("Waystone")
    tier = re.search(r"\(Tier (\d{1,2})\)", title[-1]) if way else None
    count = None
    if not way:
        counts = [s for s in lines if re.fullmatch(r"\s*\d+ uses? remaining\s*", s, re.I)]
        if len(counts) == 1 and len(counts[0].split()[0]) <= 5:
            count = int(counts[0].split()[0])
        lines = [s for s in lines if s not in counts]
    normalized = "\n".join(lines)
    return dict(kind="waystone" if way else "tablet", name=title[0], base=title[-1],
                rarity=rarity[1], tier=int(tier[1]) if tier else None, text=normalized,
                key=sha256(normalized.encode()).hexdigest()), count


def device_copy(ctx, *, id, at, session, player, foreground_pid, text, slot=None, batch=False):
    """Only call for an explicit item copy. Caller supplies verified foreground game PID."""
    if (batch or not foreground_pid or foreground_pid != ctx.pid or ctx.scene != "Atlas"
            or not player or player != ctx.watch):
        return None
    parsed = _item(text)
    if not parsed:
        return None
    item, count = parsed
    return dict(kind="device_copy", id=id, at=at, session=session, player=player,
                pid=str(ctx.pid), item=item, remaining=count,
                slot=str(slot) if slot is not None else None)


def _row(e, kind, status, **data):
    return dict(v=1, id=e["id"], kind=kind, status=status, player=e["player"],
                session=e["session"], at=e["at"], **data)


def waystone_stats(item):
    """Only numeric summary properties from the saved item, never modifier lines."""
    profile = item.get("text")
    if item.get("kind") != "waystone" or not isinstance(profile, str):
        return {}
    sections = profile.split("--------", 2)
    if len(sections) < 2 or not sections[0].startswith(("Item Class: Waystone\n", "Item Class: Waystones\n")):
        return {}
    counts = {"Monster Level", "Revives Available"}
    bonuses = {"Item Rarity", "Monster Rarity", "Pack Size", "Monster Effectiveness",
               "Waystone Drop Chance"}
    stats, seen = {}, set()
    supported = counts | bonuses
    for line in sections[1].strip().splitlines():
        label, _, value = line.partition(": ")
        if label not in supported:
            continue
        if label in seen:
            stats.pop(label, None)
            continue
        seen.add(label)
        pattern = r"\d{1,3}" if label in counts else r"[+-]?\d{1,4}%"
        value = value.removesuffix(" (augmented)")
        if re.fullmatch(pattern, value, re.ASCII):
            stats[label] = int(value.rstrip("%"))
    return stats


def _capacity(item):
    # Advanced copies give a lower bound. Ordinary copy text may omit affix labels.
    mods = len(re.findall(r"(?m)^\{ (?:Prefix|Suffix) Modifier\b", item["text"]))
    return 1 + (mods >= 3) + (mods >= 6)


def _special(e):
    area = e.get("area") or ""
    return (e.get("special") or activity(area) != "map"
            or area.endswith("_Quest") or area.startswith("MapUberBoss"))


STONE_ONLY = {"MapUberBoss_StoneCitadel_Quest"}
SIDE_AREAS = {"abyss depths", "delirium area", "temple hub", "temple"}


class MapVisits:
    """A character's layout aliases and the parent of the current excursion.

    Use one per league/player. Rebuild from ordered recorder history. A login
    discards process hints, while a known layout still points at its old run.
    """

    def __init__(self):
        self.instances = {}
        self.layouts = {}
        self.areas = set()
        self.parent = self.last = None
        self.death = False

    def copy(self):
        import copy
        visits = copy.copy(self)
        visits.areas = self.areas.copy()
        visits.layouts = self.layouts.copy()
        visits.instances = self.instances.copy()
        return visits

    def boundary(self):
        self.instances.clear()
        self.depart()

    def depart(self):
        self.last = None
        self.death = False

    def record(self, e, *, selected=False):
        area = e["area"]
        seed = "" if e.get("seed") is None else str(e["seed"])
        iid = str(e.get("client_instance_id") or "")
        layout = area, seed
        previous = self.instances.get(iid)
        prior = self.last
        retry = self.death and prior and not selected and prior[0] == area and (
            not prior[1] or not e.get("level") or prior[1] == e["level"])
        self.depart()
        if previous:
            old, run = previous
            if old[0] != area or (seed and old[1] and old != layout):
                return None
        elif seed and layout in self.layouts:
            run = self.layouts[layout]
        elif retry:
            run = self.parent
        elif not seed and area in self.areas:
            return None
        else:
            run = None
        fresh = run is None
        if fresh:
            run = (e.get("session"), e.get("run_id") or e["id"])
        self.areas.add(area)
        if iid and (not previous or seed):
            self.instances[iid] = layout, run
        if seed:
            self.layouts[layout] = run
        self.parent = run
        self.last = area, e.get("level")
        return fresh


class DeviceReplay:
    def __init__(self, visits=None):
        self.pending = self.opening = self.pid = None
        self.copy_ids = set()
        self.slots = {}
        self.visits = visits or MapVisits()
        self.runs = set()
        self.rows = []

    def release(self, status):
        if self.pending:
            self.pending["status"] = status
            self.pending = None
            self.copy_ids.clear()

    def copy(self, e):
        item = e["item"]
        if item["kind"] == "waystone":
            if self.pending and self.pending["item"]["key"] == item["key"]:
                self.copy_ids.add(e["id"])
                return
            self.release("superseded")
            self.pending = _row(e, "selection", "pending", item=item)
            self.copy_ids.add(e["id"])
            self.rows.append(self.pending)
        elif item["kind"] == "tablet":
            slot, count = e.get("slot"), e.get("remaining")
            row = _row(e, "tablet", "observed", item=item, slot=slot, remaining=count,
                       count_basis="observed" if count is not None else "unknown")
            self.rows.append(row)
            if slot is not None:
                self.slots[slot] = (e["id"], count)
            else:
                # An unlocated replacement may have displaced a known tablet.
                self.slots.clear()

    def participants(self, e, item, special):
        # Only positive device evidence can identify a participating slot.
        active = e.get("active_slots")
        locked = set(e.get("locked_slots", ()))
        cap = _capacity(item) if item and not special else 0
        eligible = e.get("slot_order", ("1", "2", "3"))[:cap]
        result = []
        for slot, (ref, n) in self.slots.items():
            if slot in locked or n == 0:
                continue
            if active is not None:
                if slot not in active:
                    continue
            elif slot not in eligible:
                # A missed stone or absent modifier labels may mask participation.
                if not special:
                    self.slots[slot] = (ref, None)
                continue
            after = n - 1 if n is not None else None
            result.append(dict(tablet_id=ref, participation="observed" if active is not None
                               else "probable", remaining=after,
                               count_basis="estimated" if after is not None else "unknown"))
            self.slots[slot] = (ref, after)
        return result

    def launch(self, e):
        # An opening means a successful new activation, never an Atlas scene or portal sighting.
        run = e.get("run_id") or e["id"]
        if run in self.runs:
            return
        self.runs.add(run)
        special = _special(e)
        direct = e.get("used_selection_id")
        selected = self.pending
        reason = "opening" if e["kind"] == "opening" else "new_entry"
        if not selected:
            reason = "missing_copy"
        elif (e.get("conflict") or (direct and direct not in self.copy_ids)
              or (e.get("item_key") and e["item_key"] != selected["item"]["key"])):
            reason, selected = "conflict", None
        elif special and not (direct or e.get("waystone_opening") or e.get("area") in STONE_ONLY):
            reason, selected = "special_destination", None
        self.release("associated" if selected else "uncertain")
        row = _row(e, "use", ("observed" if direct else "probable") if selected else "unknown",
                   area=e.get("area"), run_id=run, selection_id=selected["id"] if selected else None,
                   seed=e.get("seed"), client_instance_id=e.get("client_instance_id"),
                   observed_utc=e.get("utc"),
                   evidence="direct_use" if selected and direct else reason,
                   tablets=self.participants(e, selected and selected["item"], special))
        self.rows.append(row)
        if e["kind"] == "opening":
            self.opening = row

    def entry(self, e):
        area = e["area"]
        family = activity(area)
        if family in ("town", "hideout"):
            self.visits.depart()
            return
        if not area.startswith("Map"):
            self.visits.depart()
            if family not in SIDE_AREAS:
                self.visits.parent = None
            self.release("uncertain")
            return
        if self.opening and self.opening["area"] in (None, area) and not e.get("run_id"):
            e = dict(e, run_id=self.opening["run_id"])
        fresh = self.visits.record(e, selected=bool(self.pending or self.opening
                                  or e.get("used_selection_id") or e.get("waystone_opening")))
        if fresh is None:
            self.release("uncertain")
            return
        if self.opening:
            opened = self.opening
            if (opened["area"] in (None, area)
                    and (e.get("run_id") == opened["run_id"] or
                         (not e.get("run_id") and fresh))):
                self.opening = None
                opened["area"] = area
                opened["entry_id"] = e["id"]
                return
        if not fresh or e.get("run_id") in self.runs:
            self.release("uncertain")
            return
        self.opening = None
        self.launch(e)

    def consume(self, e):
        kind = e["kind"]
        pid = str(e["pid"]) if e.get("pid") else None
        changed = self.pid and pid and self.pid != pid
        if changed or kind in ("login", "gap", "end"):
            self.release("unlaunched" if kind == "end" else "uncertain")
            self.slots.clear()
            self.opening = None
            self.visits.depart()
            if changed or kind in ("login", "end"):
                self.visits.boundary()
        if pid:
            self.pid = pid
        if kind == "device_copy":
            self.copy(e)
        elif kind == "death":
            self.visits.death = self.visits.last is not None
        elif kind == "entry":
            self.entry(e)
        elif kind == "opening":
            self.launch(e)
        elif kind == "cancel":
            self.release("unlaunched")


def project(events):
    """Replay in source order. A corrected observation replaces its original position."""
    latest = {}
    for e in events:
        if e is None:
            continue
        key = e.get("league") or "default", e["session"], e["player"], e["id"]
        if not all(key) or datetime.fromisoformat(e["at"]).tzinfo is None:
            raise ValueError("Expected scoped observation ID and offset-aware timestamp")
        latest[key] = e
    devices = {}
    histories = {}
    for (league, session, player, _), event in latest.items():
        if (league, session, player) not in devices:
            visits = histories.setdefault((league, player), MapVisits())
            visits.boundary()
            devices[league, session, player] = DeviceReplay(visits)
        device = devices[league, session, player]
        device.consume(event)
    return [row for device in devices.values() for row in device.rows]
