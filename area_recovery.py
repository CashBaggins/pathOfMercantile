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


# Cache by atomic ring replacements, independently of wallet acceptance.
# Never open the scanner's exclusive study DB or keep the pixels.
@lru_cache(maxsize=2048)
def _tile(path, modified, size, session, start):
    return _read(path, session, start, float("inf"))


@lru_cache(maxsize=2)
def _ring(folder, stamp, session, start):
    rows = []
    for path in folder.glob("[0-9][0-9][0-9][0-9].png"):
        try:
            stat = path.stat()
            row = _tile(path, stat.st_mtime_ns, stat.st_size, session, start)
            if row and row[1]["source"] == "tab":
                rows.append(row)
        except (OSError, ValueError, KeyError, AttributeError, TypeError, SyntaxError, OverflowError, Image.DecompressionBombError):
            continue
    return tuple(rows)


def review_tabs(session, rows, states):
    """Choose a single source for a closed review, including its final checkpoint.

    None means the producer predates paired tabs. An empty result from a
    supported stream is meaningful and must not be replaced by ring data.
    A previous observation across openings is an endpoint, not proof of a
    deposit. area_items still requires item evidence and a wallet comparison.
    """
    from bisect import bisect_right
    from capture_history import tab_steps

    # A gap can be the only surviving tab record. Never fill it with a
    # stale diagnostic. Keep trace order for the producer's delta decoder.
    if not any(
        token in str(row["trace"] if "trace" in row.keys() else row)
        for row in rows for token in ("tab_v1", "tab_gap")
    ):
        return None

    starts = [s["a"] for s in states]

    def supported(at, point):
        receipt = point["receipt"]
        if not 0 <= receipt - at <= 1.5 or not states or receipt > states[-1]["b"]:
            return False
        i = bisect_right(starts, at) - 1
        j = bisect_right(starts, receipt) - 1
        if i < 0 or at >= states[i]["b"] or receipt > states[j]["b"]:
            return False
        s = states[i]
        if (point.get("shutdown") or point.get("warning")
                or point.get("panel_at_receipt") not in (None, "stash")
                or point.get("area") not in (None, s.get("code"))
                or point.get("seed") not in (None, s.get("seed"))):
            return False
        return all(
            v["focus"] == "foreground" and not v.get("login") and not v.get("unreliable")
            and v.get("panel") in (None, "stash")
            and v.get("code") == s.get("code") and v.get("seed") == s.get("seed")
            and (k == i or (not v.get("entry") and states[k - 1]["b"] == v["a"]))
            for k, v in enumerate(states[i:j + 1], i)
        )

    samples = []
    for at, meta in tab_steps(session, rows):
        # 'held' applies to the whole wallet. The producer supplies an
        # item-specific reason for bad digits and a same-item bag hold.
        if not supported(at, meta["first"]):
            meta = dict(meta, reason="unsupported capture context")
        elif meta["previous"] and not supported(
            datetime.fromisoformat(meta["prior"]["utc"]).timestamp(), meta["prior"]
        ):
            meta = dict(meta, previous=None)
        samples.append((at, meta))
    return samples


def retained_tabs(records, session, start, end):
    """Adapt optional durable copies of native tab metadata to _tab inputs.

    Capture UTC determines context. Receipt only controls availability. The
    owner supplies a scoped iterable, never a second wallet or a new launch.
    Repeated deliveries of one poll cannot create a second transition.
    """
    facts, collisions = {}, set()
    for x in records:
        try:
            if (x["session"] != session or not session or x["source"] != "tab"
                    or x["paired"] is not True or not all(isinstance(x[k], str) and x[k]
                                                          for k in ("id", "reader", "item"))):
                continue
            at = datetime.fromisoformat(x["utc"])
            if at.utcoffset() is None:
                continue
            stamp = at.timestamp()
            receipt = x["receipt"]
            if type(receipt) not in (float, int) or not start <= stamp <= receipt <= end:
                continue
            slot = tuple(x["origin"])
            if len(slot) != 2 or any(type(v) is not int or v < 0 for v in slot):
                continue
            key = x["reader"], x["id"], slot
            # A named break contradicts this item's chain. A missing
            # observation supplies neither a previous count nor a zero.
            prior = x.get("previous")
            if (
                x.get("gap") or x.get("held") or x.get("warning") or x.get("reason")
                or (prior is not None and (
                    not isinstance(prior, list) or len(prior) != 3 or prior[0] != x["item"]
                    or type(prior[1]) is not int or prior[1] < 0 or prior[2] is not None
                ))
            ):
                x = dict(x, reason="held or discontinuous", value=None)
            fact = (stamp, x["item"], x.get("value"), x.get("previous"),
                    x.get("reason"), x.get("layout"), x.get("icon_score"))
            if key not in facts:
                facts[key] = (fact, x)
            elif facts[key][0] != fact:
                collisions.add(key)
                yield stamp, dict(x, reason="conflicting poll")
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            continue
    for key, (fact, x) in facts.items():
        yield fact[0], dict(x, reason="conflicting poll") if key in collisions else x


def recent_tabs(folder, session, start, end):
    ring = folder / "live" / "capture-evidence" / "currency"
    try:
        rows = _ring(ring, ring.stat().st_mtime_ns, session, start)
    except OSError:
        return ()
    return [(at, meta) for at, meta in rows if at <= end]
