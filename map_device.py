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


_CLASS = re.compile(r"Item Class:\s*(Waystones?|(?:Precursor )?Tablets?)", re.I)
_USAGE = re.compile(
    r"(?:(\d+)\s+uses?\s+(?:remaining|left)|"
    r"(?:remaining uses?|uses? (?:remaining|left))\s*:\s*(\d+))", re.I | re.ASCII)
_LEVEL = re.compile(r"(?:Monster|Item) Level: [0-9]{1,3}")
_MOD = re.compile(r"\{ (?:Prefix|Suffix|Implicit) Modifier(?: [^{}]+)? \}")


def _uses(lines):
    """Only unambiguous remaining counts. Capacity or a range isn't a count."""
    profile, values = [], []
    for line in lines:
        text = line.strip()
        match = _USAGE.fullmatch(text)
        if match:
            values.append(match[1] or match[2])
        elif re.search(r"\buses?\s+(?:remaining|left)\b|\bremaining uses?\b", text, re.I):
            values.append(None)
        else:
            profile.append(line)
    value = values[0] if len(values) == 1 else None
    return profile, int(value) if value and len(value) <= 5 else None


def _complete_profile(body, way):
    """Bound optional verbatim stock matching. Unknown sections stay out of storage."""
    footer = ("Can be used in a Map Device, allowing you to enter a Map. Waystones can only be used once."
              if way else "Can be used in a personal Map Device to add modifiers to a Map.")
    if body[-2:] != ["--------", footer] or body.count(footer) != 1:
        return False
    in_mod = False
    for line in body[:-2]:
        if not line.isprintable() or len(line) > 240 or "@" in line or "://" in line:
            return False
        if line == "--------":
            in_mod = False
        elif _MOD.fullmatch(line):
            in_mod = True
        elif in_mod or _LEVEL.fullmatch(line) or line == "Unidentified":
            continue
        elif not (way and re.fullmatch(r"[A-Za-z ]+: [+-]?[0-9]+%?(?: \(augmented\))?", line)):
            return False
    return True


def _item(text, *, ownerless=False):
    if not isinstance(text, str) or len(text) > 16000 or "\x00" in text:
        return
    lines = text.strip().lstrip("\ufeff").splitlines()
    if "--------" not in lines or lines.index("--------") not in (3, 4) or lines[-1] == "--------":
        return
    category = _CLASS.fullmatch(lines[0])
    rarity = re.fullmatch(r"Rarity:\s*(Normal|Magic|Rare|Unique)", lines[1], re.I)
    if not category or not rarity or any(re.match(r"(?:Item Class|Item Type|Rarity)\s*:", s.strip(), re.I) for s in lines[2:]):
        return
    split = lines.index("--------")
    title = lines[2:split]
    if not all(t.strip() and t.isprintable() and len(t) <= 200 for t in title):
        return
    way = category[1].lower().startswith("waystone")
    tiers = re.findall(r"\(Tier ([0-9]{1,2})\)", title[-1]) if way else []
    tier = int(tiers[0]) if len(tiers) == 1 else None
    count = None
    if not way:
        lines, count = _uses(lines)
    normalized = "\n".join(lines)
    item = dict(kind="waystone" if way else "tablet", name=title[0], base=title[-1],
                rarity=rarity[1].title(), tier=tier, text=normalized,
                key=sha256(normalized.encode()).hexdigest())
    if ownerless:
        # The window alone cannot attribute an ownerless change. Require an
        # item header, matching base and independent game properties. Avoid
        # retaining free-form body lines outside a complete game envelope.
        body = lines[split+1:]
        base = "Waystone" if way else "Tablet"
        if not all(re.fullmatch(r"[\w '’().,\-]{1,100}", t) for t in title):
            return
        if not re.search(rf"\b{base}\b", title[-1], re.I) or not (
                count is not None or any(_LEVEL.fullmatch(s) or _MOD.fullmatch(s) for s in body)):
            return
        if not _complete_profile(body, way):
            # Keep only typed evidence. Never manufacture a stock-matchable
            # copy of a profile whose original text was not retained.
            if way:
                item["stats"] = waystone_stats(item)
                item["affixes"] = len(re.findall(r"(?m)^\{ (?:Prefix|Suffix) Modifier\b", normalized))
            item["text"] = ""
            item["profile_redacted"] = True
    return item, count


def partial_item(text):
    """Recognizable device item with uncertain interpretation. Never a selection."""
    if not isinstance(text, str) or len(text) > 16000 or "\x00" in text:
        return
    lines = text.strip().lstrip("\ufeff").splitlines()
    if not lines or not re.match(r"Item (?:Class|Type):", lines[0], re.I):
        return
    if any(re.match(r"Item (?:Class|Type):", s.strip(), re.I) for s in lines[1:]):
        return
    split = next((i for i,s in enumerate(lines[:6]) if re.fullmatch(r"-{6,}",s)), None)
    if not split or split < 2:
        return
    base = lines[split-1]
    what = re.search(r"\b(Waystone|Tablet)\b", base, re.I)
    if not what:
        return
    kind = what[1].lower()
    if kind not in lines[0].lower():
        return
    body, count = _uses(lines[split+1:])
    if not (count is not None or any(_LEVEL.fullmatch(s) or _MOD.fullmatch(s) for s in body)):
        return
    facts = dict(kind=kind)
    if kind == "tablet":
        facts["remaining"] = count
    else:
        tiers = re.findall(r"\(Tier ([0-9]{1,2})\)", base)
        facts["tier"] = int(tiers[0]) if len(tiers) == 1 else None
    return facts


def device_copy(ctx, *, id, at, session, player, foreground_pid, text, slot=None, batch=False,
                ownerless=False):
    """Only call for an explicit item copy. Caller supplies verified foreground game PID."""
    if (batch or not foreground_pid or foreground_pid != ctx.pid or ctx.scene != "Atlas"
            or not player or player != ctx.watch):
        return None
    parsed = _item(text, ownerless=ownerless)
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
    if item.get("profile_redacted") and item.get("kind") == "waystone":
        stats = item.get("stats")
        if not isinstance(stats, dict):
            return {}
        return {k: v for k, v in stats.items() if isinstance(v, int) and not isinstance(v, bool)}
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
    if item.get("profile_redacted"):
        mods = item.get("affixes", 0)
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
        self.selection_uncertain = False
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
            self.selection_uncertain = False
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
        elif self.selection_uncertain and not direct:
            reason, selected = "unresolved_copy", None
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
        if kind == "device_unresolved" or (kind == "gap" and e.get("scope") == "copy"):
            # A failed read is not a logout. Keep the declaration, but a
            # competing stone prevents later automatic assignment to it.
            if self.pending and (kind == "gap" or e.get("facts", {}).get("kind") == "waystone"):
                self.selection_uncertain = True
            return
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
