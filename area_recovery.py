"""Optional location clues from the existing native diagnostic ring. No OCR or writes."""
from collections import defaultdict
from datetime import datetime
from functools import lru_cache
import io
import json

from PIL import Image

from capture_evidence import LIMITS, VERSION
from inventory_value import covered


def _read(path, session, start, end, *, reread=None):
    with path.open("rb") as stream:
        data = stream.read(LIMITS["currency"][1] + 1)
    if len(data) > LIMITS["currency"][1]:
        return
    with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
        if image.size != (68, 68) or image.mode != "RGB":
            return
        meta = json.loads(image.info["observation"])
        image.verify()
    if (
        meta["version"] != VERSION
        or meta["session"] not in (None, session)
        or not meta.get("reader")
        or meta["source"] not in ("bag", "tab")
        or not isinstance(meta["paired"], bool)
    ):
        return
    at = datetime.fromisoformat(meta["utc"])
    if at.utcoffset() is None or not start <= at.timestamp() <= end:
        return
    if reread is not None and meta["reason"] == "digits" and meta["value"] is None:
        meta = reread(data, meta)
    if meta["reason"] is not None or type(meta["value"]) is not int:
        return
    return at.timestamp(), meta


@lru_cache(maxsize=3)
def _samples(folder, session, start, end):
    """One bounded metadata pass per new receipt, never per display tick."""
    return _scan(folder, session, start, end)


def _scan(folder, session, start, end, reread=None):
    rows = []
    try:
        for path in folder.glob("[0-9][0-9][0-9][0-9].png"):
            try:
                if row := _read(path, session, start, end, reread=reread):
                    rows.append(row)
            except (OSError, ValueError, KeyError, AttributeError, TypeError, SyntaxError, OverflowError, Image.DecompressionBombError):
                continue  # Missing, incomplete and rotated files give no evidence.
    except OSError:
        return ()
    return tuple(rows)


def deposits(samples, item, quantity, balance, lower, stash_start, confirmed):
    """Require a separate, synchronized positive stash read and same-slot vacancy.

    A single cell is only a lower bound. Never sum frames or infer a missing item
    from an absent sample. The caller checks that both paired bags had zero.
    """
    seen = []
    tabs = set()
    empty = defaultdict(set)
    for t, meta in samples:
        if not lower <= t <= confirmed:
            continue
        xy = meta.get("origin")
        if (
            not isinstance(xy, list)
            or len(xy) != 2
            or not all(isinstance(n, int) and not isinstance(n, bool) for n in xy)
        ):
            continue
        slot = tuple(xy)
        reader = meta["reader"]
        if not isinstance(reader, str):
            continue
        if not meta["paired"]:
            if (
                meta["source"] == "bag"
                and meta.get("item") == item
                and meta["value"] == quantity
                and t < stash_start
                and type(meta.get("icon_score")) in (int, float)
                and 0 < meta["icon_score"] <= 1
            ):
                seen.append((t, reader, slot))
        elif t >= stash_start:
            previous = meta.get("previous")
            if (
                meta["source"] == "tab"
                and meta.get("item") == item
                and meta["value"] == balance
                and (
                    previous in (None, [item, balance - quantity, None])
                    or (balance == quantity and previous == [None, 0, None])
                )
            ):
                tabs.add((t, reader))
            if (
                meta["source"] == "bag"
                and meta.get("item") is None
                and meta["value"] == 0
                and meta.get("previous") == [item, quantity, None]
            ):
                empty[reader, slot].add(t)
    return {t for t, reader, slot in seen if any((u, reader) in tabs for u in empty[reader, slot])}


def lookup(folder, session, start, anchors):
    """Return an optional first-sighting lookup. It cannot create a wallet movement."""
    ring = folder / "live" / "capture-evidence" / "currency"
    checks = {
        t: (wallet, bag, scope)
        for t, wallet, bag, scope in anchors
        if wallet is not None and bag is not None
    }
    through = max(checks, default=start)

    def samples():
        return _samples(ring, session, start, through)

    def find(spans, movement, lower):
        t, item = movement["confirmed"], movement["item"]
        if (
            t not in checks
            or spans[-1].get("panel") != "stash"
            or spans[-1]["focus"] != "foreground"
            or t != movement["t"]
        ):
            return
        wallet, bag, scope = checks[t]
        if bag.get(item) or not wallet.get(item) or not covered({item}, scope):
            return
        # Only the closing continuous stash visit can corroborate a deposit.
        stash_start = spans[-1]["a"]
        for span in reversed(spans):
            if span.get("panel") != "stash" or span["focus"] != "foreground":
                break
            stash_start = span["a"]
        if not any(s["wallet"] == "visible" and s["kind"] == "map" for s in spans):
            return
        times = deposits(
            samples(),
            item,
            movement["delta"],
            wallet[item],
            lower,
            stash_start,
            t,
        )
        return min(times, default=None)

    find.samples = samples
    return find
