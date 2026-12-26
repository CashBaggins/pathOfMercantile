"""Read-only views of existing capture facts, independent of collection events.

Pass Archive.observations(stream) or LiveFeed.samples.values(). Keep the frame
ID and capture time on each side. Nothing here is a receipt or a sale.
"""
from collections import Counter
from dataclasses import dataclass

from .events import conflicting_amount, ordered, summarize, visits


@dataclass(frozen=True)
class View:
    frame: dict
    earnings: dict | None  # observed page only, None if incomplete
    bag: dict | None  # full native read only


def _grid(frame, side):
    return {x["slot"]: x for x in frame["items"] if x["side"] == side}


def _readable(x):
    return x.get("name") and not x.get("reason") and (x.get("n") or 0) > 0


def _page(frame, asset=None):
    page = Counter()
    for x in _grid(frame, "merchant").values():
        # Only a digits-only rejection leaves a verified identity. A weak
        # icon, unknown or obscured slot could be another stack of the asset.
        if (
            asset
            and x.get("name")
            and x["name"] != asset
            and x.get("reason") == "digits"
        ):
            continue
        if not _readable(x):
            return None
        page[x["name"]] += x["n"]
    return dict(page)


def history(samples):
    """Chronological visits. A partial frame never inherits a previous total."""
    for group in visits(ordered(samples)):
        yield [View(f, _page(f), f.get("native_bag")) for f in group]


def last_observed(samples):
    """Last complete view per source and producer, never a current balance."""
    result = {}
    for visit in history(samples):
        for view in visit:
            for side in ("earnings", "bag"):
                if getattr(view, side) is not None:
                    result[view.frame["stream"], side] = view
    return result


def _bag_change(before, after, asset, decrease):
    # A visible stack increase can corroborate a page change even when a
    # different bag cell failed. A missing bag cell cannot prove a deficit.
    if before.bag is not None and after.bag is not None:
        delta = after.bag.get(asset, 0) - before.bag.get(asset, 0)
        if delta != decrease:
            return "conflicting native change"
    frames = before.frame, after.frame
    if any(f["controls"]["bag"] < 0.70 for f in frames):
        return "bag unavailable"
    left, right = (_grid(f, "bag") for f in frames)
    for frame, grid in zip(frames, (left, right)):
        for cell in frame.get("bag_cells", ()):
            slot = (cell["row"] - 1) * 12 + cell["column"] - 1
            x = grid.get(slot, {})
            if asset not in (x.get("name"), cell["item"]):
                continue
            if not _readable(x):
                return "bag cell unresolved"
            if (cell["item"], cell["quantity"]) != (x["name"], x["n"]):
                return "conflicting native cell"
    totals = [0, 0]
    seen = False
    for slot in left.keys() | right.keys():
        pair = left.get(slot), right.get(slot)
        if not any(x and x.get("name") == asset for x in pair):
            continue
        seen = True
        for i, x in enumerate(pair):
            if x and (x.get("name") != asset or not _readable(x)):
                return "bag cell unresolved"
            if x:
                totals[i] += x["n"]
    if not seen:
        return "no located stack"
    for view, n in zip((before, after), totals):
        if view.bag is not None and view.bag.get(asset, 0) != n:
            return "conflicting native total"
        if view.frame.get("positive_only", {}).get(asset, 0) > n:
            return "native evidence exceeds visible total"
    delta = totals[1] - totals[0]
    return (
        "matching visible change" if delta == decrease else "different visible change"
    )


def comparisons(samples):
    """Review only. Successive readable amounts, never linked across a break.

    An intervening obstruction is not an observed zero. Keep both original
    endpoints and explicitly label such clues. Never feed them to events.
    """
    for group in history(samples):
        previous = {}
        for i, after in enumerate(group):
            assets = {
                x["name"]
                for x in _grid(after.frame, "merchant").values()
                if _readable(x)
            }
            for asset in sorted(assets | previous.keys()):
                right = _page(after.frame, asset)
                if right is None:
                    continue
                amount = right.get(asset, 0)
                j, prior = previous.pop(asset, (i, 0))
                if amount:
                    previous[asset] = i, amount
                if prior <= amount:
                    continue
                before = group[j]
                decrease = prior - amount
                reason = _bag_change(before, after, asset, decrease)
                if j + 1 < i and reason == "matching visible change":
                    start = summarize(before.frame)[0][1][asset]
                    end = summarize(after.frame)[0][1][asset]
                    reason = (
                        "conflicting intermediate amount"
                        if conflicting_amount(
                            (v.frame for v in group[j + 1 : i]),
                            asset,
                            prior,
                            start,
                            end,
                        )
                        else "matching endpoints across held cells"
                    )
                yield before, after, asset, decrease, reason
