"""Offline adapter and JSONL replay. Never opens the desktop, profile or wallet."""
from __future__ import annotations

from dataclasses import asdict
from functools import lru_cache
import json
import sys

from partial_wallet import Cell, Confirmed, Grid, Poll, Shadow, Slot
from stash_coverage import dedicated_page


@lru_cache
def positions(panel, layout):
    """Expected locations come from the project, never from an observed subset."""
    import currency_tab as ct
    import dedicated_tabs as tabs

    if panel == "currency" and layout in (1, 2):
        page = {**{p: n for n, p in {**ct.FIXED, **ct.TIER_SLOTS}.items()}, **dict.fromkeys(ct.FLEX)}
    elif panel == "essence" and layout == 2:
        page = tabs.EXPANDED
    elif layout == 1 and panel in tabs.SLOTS:
        page = tabs.SLOTS[panel]
    else:
        raise ValueError("unknown paired layout")
    return tuple(
        (xy, Slot(f"{panel}/{xy[0]}/{xy[1]}", False, fixed)) for xy, fixed in page.items()
    ) + tuple((xy, Slot(f"bag/{xy[0]}/{xy[1]}", True)) for xy in ct.BAG)


def grid(panel, layout):
    return Grid(panel, layout, tuple(slot for _, slot in positions(panel, layout)))


def ownership(exclusive, coverage):
    """Allow a coverage audit to subtract from an explicit allowlist, never add.

    A page visit, past empty flex slot or absence of a conflict in the old
    coverage record is insufficient to establish exclusivity.
    """
    blocked = {}
    for field in ("manual", "held", "overlap", "portable", "deferred"):
        for name in coverage.get(field, ()):
            blocked.setdefault(name, field)
    for name, page in exclusive.items():
        if not page or page != (dedicated_page(name) or "currency"):
            blocked.setdefault(name, "uncertified owner")
        for other, view in coverage.get("views", {}).items():
            if other != page and (view.get("stacks", {}).get(name) or name in view.get("unknown", ())):
                blocked.setdefault(name, "other page unresolved")
    return blocked


def describe(capture, slot, result, ref=""):
    """Convert one stock read_slot result, including ignored and failed cells."""
    item, count, issue, score = result
    fields = dict(icon_score=None if score is None else float(score), evidence=ref)
    if (
        not issue
        and item is None
        and count == 0
        and isinstance(count, int)
        and not isinstance(count, bool)
    ):
        return Cell(capture, slot.key, "empty", count=0, **fields)
    if item and not issue and isinstance(count, int) and not isinstance(count, bool) and count > 0:
        return Cell(capture, slot.key, "stack", item, count, **fields)
    if item and issue == "digits":
        return Cell(capture, slot.key, "quantity", item, reason=issue, **fields)
    # In particular (None, None, None, score) isn't positive exclusion.
    # An identity failure in a free slot has an unbounded candidate set.
    return Cell(capture, slot.key, "ambiguous", reason=issue or "unclassified", **fields)


def decode(reader, poll, tiles):
    """Replay pre-cut RGB tiles. Caller independently supplies pair/guard facts.

    Production integration should tap the existing results via describe, not
    repeat this offline decoding pass. No screenshot or second OCR path.
    """
    import dedicated_tabs

    cells = []
    for xy, slot in positions(poll.panel, poll.layout):
        image = tiles.get(slot.key)
        if image is None or image.shape != (68, 68, 3) or image.dtype != "uint8":
            continue
        if slot.bag or poll.panel == "currency":
            result = reader.read_slot(image, xy, slot.fixed, bag=slot.bag)
        else:
            result = dedicated_tabs.read_slot(reader, poll.panel, xy, image, layout=poll.layout)
        cells.append(describe(poll.capture, slot, result))
    return tuple(cells)


def reducer(plan):
    if plan["schema"] != "partial-wallet-plan/v1":
        raise ValueError("unknown plan")
    owners = plan["owners"]
    return Shadow(
        plan["league"],
        plan["revision"],
        tuple(grid(*pair) for pair in plan["layouts"]),
        owners,
        seed={k: Confirmed(**v) for k, v in plan["seed"].items()},
        blocked=ownership(owners, plan["coverage"]),
        last_full_ms=plan.get("last_full_ms"),
        observation_policy=plan.get("observation_policy", "legacy/v1"),
    )


def replay(lines):
    """A replay starts at the plan. A partial tail can never become a poll."""
    shadow = None
    for line in lines:
        if not line.endswith("\n"):
            raise ValueError("interrupted record, replay from complete input")
        data = json.loads(line)
        if shadow is None:
            shadow = reducer(data)
            continue
        if data.pop("schema") != "paired-cells/v1":
            raise ValueError("unknown poll")
        data["cells"] = tuple(Cell(**cell) for cell in data["cells"])
        yield shadow.observe(Poll(**data))
    if shadow is None:
        raise ValueError("missing plan")


if __name__ == "__main__":
    for receipt in replay(sys.stdin):
        print(json.dumps(asdict(receipt), allow_nan=False, separators=(",", ":")))
