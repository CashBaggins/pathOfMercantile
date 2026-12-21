"""Replay the existing wallet and bag evidence. No writes or trading inputs."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import json
import sqlite3

from gold_activities import map_scene


def receipt(row, current, unpack):
    """Read a quantity event identically in the live display and the exit report."""
    kind = row.get("Event")
    if kind not in ("Reference", "Inventory", "Edit") and not (
        current is None and kind == "Refresh"
    ):
        return None  # Scans and price refreshes can carry stale quantities.
    wallet = unpack(row)
    if kind == "Reference" and wallet == current:
        return None
    audit = None
    if kind == "Inventory" and row.get("BalanceRead"):
        try:
            audit = json.loads(row["BalanceRead"])
        except ValueError:
            pass  # A damaged audit still resets the bag baseline.
    return datetime.fromisoformat(row["Timestamp"]).timestamp(), wallet, audit


def counts(data):
    if not isinstance(data, dict) or any(
        not k or not isinstance(v, int) or isinstance(v, bool) or v < 0
        for k, v in data.items()
    ):
        raise ValueError("Invalid currency counts")
    return {k: v for k, v in data.items() if v}


def paired(audit, wallet):
    """A manually corrected read might disagree with one or both OCR panels."""
    if not audit or audit.get("warnings") or "stash" not in audit or "bag" not in audit:
        return None
    bag = counts(audit["bag"])
    total = Counter(counts(audit["stash"])) + Counter(bag)
    if any(
        wallet.get(k, 0) != total[k]
        for k in audit["stash"].keys() | audit["bag"].keys()
    ):
        return None
    # A dedicated page confirms only its own names. Preserve other bag
    # stacks as a comparison baseline without claiming their stash amounts.
    carried = counts(audit.get("carried", bag))
    if any(carried.get(k, 0) != n for k, n in audit["bag"].items()):
        return None
    return carried


def anchors(db, receipts, start, end, states):
    """Join even unchanged checks to the last ledger quantities. Old checks have no split."""
    events = []
    audited = set()
    initial = None
    for t, wallet, audit in receipts:
        if t < start:
            initial = wallet
        elif t <= end:
            events.append((t, wallet, paired(audit, wallet), (audit or {}).get("coverage")))
            if audit:
                audited.add(audit.get("at"))
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='currency_checks'"
    ).fetchone():
        columns = {r[1] for r in db.execute("PRAGMA table_info(currency_checks)")}
        split = "bag" if "bag" in columns else "NULL"
        field = "coverage" if "coverage" in columns else "NULL"
        for at, raw, coverage in db.execute(f"SELECT first_utc,{split},{field} FROM currency_checks"):
            t = datetime.fromisoformat(at).timestamp()
            if at in audited or not start <= t <= end:
                continue
            bag = counts(json.loads(raw)) if raw else None
            if bag is None:
                # Before split persistence only trust a stash observation covering that instant.
                for s in states:
                    if s["a"] <= t < s["b"] and s.get("bag"):
                        view = json.loads(s["bag"])
                        if view["stash"]:
                            bag = counts(view["counts"])
                        break
            events.append((t, None, bag, json.loads(coverage) if coverage else None))
    return initial, sorted(events, key=lambda e: e[0])


def opening_credit(audit, matched):
    """First sight of stored items isn't income. Keep independently seen gains."""
    if not audit or audit.get("warnings") or not audit.get("opening"):
        return {}
    return {k: max(0, n - max(0, matched.get(k, 0)))
            for k, n in counts(audit["opening"]).items()}


def settled(movements, before, after, stamp):
    """Move supported units to first sight. Leave the unexplained remainder at sync."""
    by_item = defaultdict(list)
    for m in movements:
        by_item[m["item"]].append(m)
    for item, group in by_item.items():
        actual = after.get(item, 0) - before.get(item, 0)
        total = sum(m["delta"] for m in group)
        # No guessing which observation survived a reversal or a partial mismatch.
        if actual and (
            total == actual
            or (
                abs(total) < abs(actual) and all(m["delta"] * actual > 0 for m in group)
            )
        ):
            for m in group:
                yield dict(m, confirmed=stamp)


def add_context(s, trace):
    """Preserve continuity boundaries in both the desktop and exit-report readers."""
    if trace:
        try:
            data = json.loads(trace)
            if data.get("bag_items"):
                s["bag_items"] = counts(data["bag_items"])
            if data.get("panels") is False or data.get("log") is False:
                s["unreliable"] = True
            kinds = {e["kind"] for e in data.get("events", [])}
            s.update(seed=data.get("seed"), login="login" in kinds, entry="entry" in kinds)
        except (ValueError, TypeError, KeyError, AttributeError):
            # A damaged boundary must not allow a bag comparison across characters.
            s["login"] = True
    return s


def replay(states, initial, events, *, live):
    """Walk a single session. A panel or recording gap breaks the bag comparison."""
    wallet = initial
    previous = zone = None
    from_check = False
    interrupted = False
    moves = []
    pending = Counter()
    queue = iter(events)
    event = next(queue, None)
    last_end = None
    for s in [*states, None]:
        while event and (s is None or event[0] <= s["a"]):
            stamp, updated, bag = event[:3]
            scope = event[3] if len(event) > 3 else None
            if updated is None:  # unchanged paired check
                updated = wallet
            keep = []
            if wallet is not None and updated is not None and bag is not None:
                if scope:
                    # A dedicated tab confirms its own items only. Do not lose
                    # an unrelated pickup awaiting its own paired check.
                    if scope["panel"] == "currency":
                        deferred = set(scope["deferred"])
                        if "paired_items" in scope and moves:
                            from stash_coverage import dedicated_page
                            confirmed = set(scope["paired_items"])
                            deferred.update(m["item"] for m in moves
                                            if m["item"] not in confirmed and dedicated_page(m["item"]))
                    else:
                        deferred = {m["item"] for m in moves} - set(scope["confirmed"])
                    keep = [m for m in moves if m["item"] in deferred]
                    moves = [m for m in moves if m["item"] not in deferred]
                yield from settled(moves, wallet, updated, stamp)
            moves = keep
            pending.clear()
            for m in moves:
                pending[m["item"]] += m["delta"]
            wallet = updated
            previous = (
                bag
                if wallet is not None
                and bag is not None
                and all(n <= wallet.get(k, 0) + pending[k] for k, n in bag.items())
                else None
            )
            from_check = previous is not None
            zone = None
            interrupted = True
            event = next(queue, None)
        if s is None:
            break
        if s.get("login"):
            # A new login may expose another bag. Neither bag is a transfer receipt.
            moves.clear()
            pending.clear()
            previous = None
            from_check = False
        place = (s["code"], s["scene"])
        gap = last_end is not None and s["a"] > last_end
        last_end = s["b"]
        if gap or s["focus"] == "unobserved":
            previous = None
        if s.get("entry") or place != zone or s["focus"] != "foreground" or map_scene(place[1]):
            interrupted = True
        view = json.loads(s["bag"]) if s.get("bag") else None
        if s["panel"] not in (None, "map") or (view and view["stash"]):
            if (
                from_check
                and view
                and view["stash"]
                and s["panel"] in (None, "stash")
                and counts(view["counts"]) == previous
            ):
                continue
            previous = None
            from_check = False
            continue
        if (
            not view
            or wallet is None
            or s["focus"] != "foreground"
            or s["wallet"] != "visible"
        ):
            continue
        if view.get("stash") is not False:
            raise ValueError("Ambiguous inventory source")
        bag = counts(view["counts"])
        if previous is not None:
            for name in sorted(previous.keys() | bag.keys()):
                delta = bag.get(name, 0) - previous.get(name, 0)
                if not delta or wallet.get(name, 0) + pending[name] + delta < 0:
                    continue
                pending[name] += delta
                exact = not interrupted and all(place)
                moves.append(
                    dict(
                        t=s["a"],
                        item=name,
                        delta=delta,
                        seen=place[1],
                        area=place[0] if exact else None,
                        scene=place[1] if exact else None,
                        confirmed=None,
                    )
                )
        previous, zone, interrupted = bag, place, False
        from_check = False
    if live:
        yield from moves


def for_session(db, receipts, states, start, end, live):
    initial, events = anchors(db, receipts, start, end, states)
    return list(replay(states, initial, events, live=live))


def recent(folder, changes):
    """Include closed sessions crossing a rolling cutoff, but never carry estimates across sessions."""
    if not changes.session or not changes.receipts:
        return []
    path = (folder / "observations.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True, timeout=0.1)) as db:
        db.execute("BEGIN")
        db.row_factory = sqlite3.Row
        return recent_in_snapshot(db, changes)


def recent_in_snapshot(db, changes):
    """Caller owns the read transaction shared with session time and gold."""
    if not changes.session or not changes.receipts:
        return []
    columns = {r[1] for r in db.execute("PRAGMA table_info(gold_states)")}
    if "bag" not in columns:
        return []
    trace = "trace" if "trace" in columns else "NULL"
    moves = []
    sessions = db.execute(
        """SELECT * FROM gold_sessions WHERE seen>=? OR id=? ORDER BY start""",
        (changes.starts["7 days"], changes.session[0]),
    )
    for row in sessions:
        # Preserve boundaries and panel evidence without decoding screenshots.
        states = list(
            map(
                lambda row: add_context(dict(row), row["trace"]),
                db.execute(
                    f"""
            SELECT start AS a, stop AS b, focus, wallet_state AS wallet, area AS code,
                   scene, panel, bag, {trace} AS trace FROM gold_states WHERE session=? ORDER BY start""",
                    (row["id"],),
                ),
            )
        )
        if any(s["bag"] for s in states):
            live = row["ended"] is None and row["id"] == changes.session[0]
            end = max(row["seen"], changes.receipts[-1][0]) if live else row["seen"]
            moves.extend(
                for_session(db, changes.receipts, states, row["start"], end, live)
            )
    return moves


def adjusted(wallet, moves, cutoff=None):
    """At cutoff, include units already seen whose ledger receipt had not arrived yet."""
    out = Counter(wallet)
    for m in moves:
        if cutoff is None:
            include = m["confirmed"] is None
        else:
            include = m["t"] < cutoff and (
                m["confirmed"] is None or cutoff <= m["confirmed"]
            )
        if include:
            out[m["item"]] += m["delta"]
    return {k: v for k, v in out.items() if v}
