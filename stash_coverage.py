"""Merge paired observations into the existing wallet, never sum old bag sightings.

The audit and currency_checks carry location evidence. my_currency.json remains
the single balance. Absence in a positive-only view is deliberately unknown.
"""
from contextlib import closing
from datetime import datetime
from functools import lru_cache
import json
from pathlib import Path
import sqlite3


STORAGE_REVISION = 2


@lru_cache(maxsize=1)
def _families():
    catalog = json.loads(Path(__file__).with_name("currency_extras.json").read_text(encoding="utf-8"))
    return {k: family.lower() for family in
            ("Runes", "Idols", "SoulCores", "Breach", "Delirium", "Fragments")
            for k in catalog[family]}


def _paired_material(item):
    # These already had a positive paired Currency + bag route. Keep it,
    # but no longer infer sales when they leave for unseen storage.
    return (item == "Verisium" or item.endswith(" Verisium") or "'s Crest of the " in item
            or item == "Veridical Starlit Ore")


def dedicated_page(item, *, scope=None):
    """Current custody risk, or the rules in effect when a receipt was issued."""
    # Before revision 2 the reader explicitly recorded local splits (including
    # zeroes) for these names without listing them in paired_items. Applying
    # today's rules retroactively would discard unrelated whole-bag baselines.
    if scope is None or "storage_revision" in scope:
        # Alloys and Sagas are quoted across several other price families.
        if (_paired_material(item) or item.endswith((" Alloy", "'s Saga", " Artifact", " Flux"))
                or item in ("Exotic Coinage", "Runic Splinter", "Thaumaturgic Flux (unknown level)")):
            return "expedition"
    # No legacy paired reader could identify these new item forms.
    if item == "Expedition Logbook":
        return "expedition"
    if item.endswith(" Wombgift"):
        return "breach"
    if item.endswith(" Essence") or item.startswith((
            "Essence of ", "Lesser Essence of ", "Greater Essence of ", "Perfect Essence of ")):
        return "essence"
    if item.startswith("Omen of ") or item == "An Audience with the King":
        return "ritual"
    if "Rune" in item.split():
        return "runes"
    if item.endswith(" Idol") or item.startswith("Idol of "):
        return "idols"
    if "Soul Core of " in item:
        return "soulcores"
    return _families().get(item)


@lru_cache(maxsize=1024)
def minimum_only(item):
    """No established paired balance for these routes, even on a clean visit."""
    owner = dedicated_page(item)
    if owner == "essence":
        from dedicated_tabs import GROUPS
        return item not in GROUPS["essence"]
    if owner == "expedition":
        return not _paired_material(item)
    # A family suffix alone does not establish a paired route. Conversely
    # a missing quote is no reason to discard an existing calibrated item.
    if owner in ("idols", "soulcores", "breach"):
        from stack_marks import LIMITS
        return item.endswith(" Wombgift") or item not in LIMITS
    return False


def observed(views, panel, item):
    """Last directly observed stash amount, including zero, or None."""
    view = views.get(panel)
    if not view or item in view.get("unknown", ()):
        return None
    stack = view["stacks"].get(item)
    if stack:
        return stack
    if minimum_only(item):
        return None
    if stack == 0:
        return 0
    if panel == "essence" and view.get("layout") in (1, 2):
        from dedicated_tabs import GROUPS
        if item in GROUPS["essence"]:
            return 0
    if panel == "currency" and dedicated_page(item):
        return 0
    return None


def reconcile(reading, saved, prior, at):
    """Project the visible scope. Carry hidden totals and flag unresolved movements."""
    from dedicated_tabs import GROUPS
    panel = reading.panel
    views = prior.get("views", {})
    held = set(prior.get("held", ()))
    overlap = set(prior.get("overlap", ()))
    # A general-purpose Essence cell is a third possible location alongside
    # Currency and the item's owner page. Remember that risk across restarts,
    # even for ordinary currencies without a dedicated owner.
    portable = set(prior.get("portable", ()))
    if panel == "essence":
        portable.update(k for k, n in reading.stash.items() if n and k not in GROUPS[panel])
    current = dict(at=at, stacks={k: n for k, n in reading.stash.items()
                                  if n and (k in portable or dedicated_page(k))},
                   bag={k: n for k, n in reading.bag.items() if n and (k in portable or dedicated_page(k))})
    # A bag stack can also be seen on a visit to an unrelated page. Keep
    # its units on this view only. An unseen owner is neither a sale nor a
    # confirmed acquisition, even if the prior balance happens to match.
    held.update(item for item in current["bag"] if item not in reading.stash and minimum_only(item))
    visible_stash = reading.stash.copy()
    if panel == "essence":
        current.update(layout=reading.layout, unknown=sorted(GROUPS[panel].difference(reading.stash)))
        # A clean view proves the four auxiliary cells only. Reconcile a
        # withdrawal with the same-frame bag, never with a prior bag.
        if not reading.warnings:
            for item in portable:
                visible_stash.setdefault(item, 0)
    elif panel != "currency":
        # Positive-only pages can lose a stack without proving a zero.
        for item in views.get(panel, {}).get("stacks", {}):
            if item not in reading.stash and saved.get(item):
                held.add(item)
    # Do not let a synthetic overflow zero or a dedicated page erase
    # unresolved ownership. Hold only those names, including from funding.
    aliases = set(getattr(reading, "bag_aliases", ()))
    if aliases:
        held.update(aliases)
        current["unknown"] = sorted(aliases.union(current.get("unknown", ())))
        for item in aliases:
            visible_stash.pop(item, None)
    updated = saved.copy()
    stash, bag, opening = {}, {}, {}
    for item, count in visible_stash.items():
        # A synthetic zero for a checked overflow cell cannot also prove a
        # missing bag entry, e.g. after a catalog or reader change.
        if item not in reading.bag:
            if saved.get(item):
                held.add(item)
            continue
        carried = reading.bag[item]
        visible = count + carried
        old = saved.get(item, 0)
        owner = dedicated_page(item)
        if owner and minimum_only(item):
            if old or visible:
                held.add(item)
            continue
        if item in portable:
            # Conflicting positive locations may show the same stack twice.
            # Even a larger second observation cannot settle the difference.
            overlap.discard(item)
            hidden = max((view.get("stacks", {}).get(item, 0) for key, view in views.items()
                          if key != panel), default=0)
            if hidden and count:
                overlap.add(item)
                held.add(item)
                continue
            if visible < old:
                if visible or hidden != old or views.get(panel, {}).get("stacks", {}).get(item):
                    held.add(item)
                continue
            if not visible:
                continue
            if panel == "essence" and observed(views, panel, item) is None:
                discovery = min(count, visible - old)
                if discovery:
                    opening[item] = discovery
            held.discard(item)
        elif owner:
            other = owner if panel == "currency" else "currency"
            hidden = observed(views, other, item)
            previously = observed(views, panel, item)
            overlap.discard(item)
            if hidden:
                # A -> B -> A can be a single transfer. Keep only this
                # visit's minimum while two pages appear to hold the stack.
                if count:
                    overlap.add(item)
                    held.add(item)
                    continue
                if visible < old:
                    if visible or old != hidden or panel == owner:
                        held.add(item)
                    continue
            elif panel == "currency" and not visible and not old:
                # Never turn an empty flex slot into a global zero. A pickup
                # may have gone to a tab that has never been seen.
                continue
            elif panel != "essence" and visible < old:
                # Affinity can forward deposits to the hidden owner even while
                # the Currency tab stays selected. Wait for the owner's view.
                held.add(item)
                continue
            if panel == owner and previously is None:
                # Only first-seen stored units can be opening capital. Do not
                # subtract the value of a stack already owned in the bag.
                discovery = min(count, max(0, count + carried - old))
                if discovery:
                    opening[item] = discovery
            held.discard(item)
        stash[item], bag[item] = count, carried
        if item in saved or count or carried:
            updated[item] = count + carried

    # A partial tab may reveal the bag but cannot update unrelated quantities.
    # Record the actual bag independently for replay and transfer detection.
    held.update(k for k in reading.unknown if saved.get(k))
    coverage = dict(storage_revision=STORAGE_REVISION, panel=panel, views={**views, panel: current},
                    held=sorted(held), overlap=sorted(overlap))
    if aliases:
        coverage["bag_aliases"] = sorted(aliases)
    if portable:
        coverage["portable"] = sorted(portable)
    # A visit to an unrelated page must not restore funding for an
    # unresolved item. Only a confirmation in scope clears its deferral.
    deferred = set(prior.get("deferred", ())).difference(stash)
    if panel == "currency":
        deferred.update(k for k in reading.stash if k not in stash and saved.get(k))
        coverage["paired_items"] = sorted(k for k in stash if dedicated_page(k))
    else:
        coverage["confirmed"] = sorted(stash)
    if panel == "currency" or deferred:
        coverage["deferred"] = sorted(deferred)
    # A different page cannot resolve outstanding Currency questions.
    unresolved = {k: t for k, t in prior.get("unresolved", {}).items() if k not in stash}
    corrections = set(prior.get("corrections", ())) - stash.keys()
    if unresolved:
        coverage["unresolved"] = unresolved
    if corrections:
        coverage["corrections"] = sorted(corrections)
    return updated, stash, bag, coverage, opening


def needs_receipt(prior, current):
    """Without currency_checks, preserve changes of custody even at unchanged totals."""
    if prior.get("panel") == "currency_partial":
        return True
    for key in ("held", "deferred", "overlap", "manual", "portable", "corrections", "bag_aliases"):
        if set(prior.get(key, ())) != set(current.get(key, ())):
            return True
    # Even before the first hold, losing a split on reload can make a
    # later empty owner tab appear to have liquidated a hidden stack.
    panel = current["panel"]
    old = prior.get("views", {}).get(panel, {})
    view = current["views"][panel]
    if any(old.get(k, {}) != view.get(k, {}) for k in ("stacks", "bag")):
        return True
    # A page change retires the displayed minimum. Ignore clock ticks.
    return bool(current["held"]) and prior.get("panel") != panel


def funding_counts(wallet, coverage):
    """Conservative input before outstanding orders. Never add provisional gains."""
    held = set().union(*(coverage.get(k, ()) for k in ("held", "manual", "overlap", "deferred")))
    return {k: n for k, n in wallet.items() if n and k not in held}


def latest_check(db_path):
    """Include unchanged checks. Read old databases without migrating them."""
    if not db_path.is_file():
        return None
    with closing(sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro", uri=True, timeout=.1)) as db:
        cols = {r[1] for r in db.execute("PRAGMA table_info(currency_checks)")}
        if not cols:
            return None
        field = "bag" if "bag" in cols else "NULL"
        scope = "coverage" if "coverage" in cols else "NULL"
        return db.execute(f"SELECT confirmed_utc,{field},{scope} FROM currency_checks "
                          "ORDER BY confirmed_utc DESC LIMIT 1").fetchone()


def latest(folder):
    """Read-only interface for portfolio sizing. Propagate errors to the caller."""
    import wealth
    row = latest_check(folder / "observations.sqlite3")
    audit = wealth.last_read(folder) or {}
    if row and row[2] and (not audit or datetime.fromisoformat(row[0]) >=
                           datetime.fromisoformat(audit["at"])):
        return json.loads(row[2])
    return audit.get("coverage", {})
