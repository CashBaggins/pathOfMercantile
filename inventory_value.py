"""Replay the existing wallet and bag evidence. No writes or trading inputs."""
from collections import Counter, defaultdict
from datetime import datetime
import json
from observation_snapshot import read_snapshot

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
    # A legacy Inventory row can establish quantities without a usable bag split.
    # Keep it distinct from an intentional manual edit.
    audit = {} if kind == "Inventory" else None
    if kind == "Inventory" and row.get("BalanceRead"):
        try:
            audit = json.loads(row["BalanceRead"]) or {}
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
            scope = (audit or {}).get("coverage")
            if scope and scope.get("panel") == "currency_partial":
                # Only replay these explicitly checked splits. An incomplete
                # bag is never the baseline for a future bag subtraction.
                keys = set(scope.get("confirmed", ()))
                stash, split = audit.get("stash", {}), audit.get("bag", {})
                if (audit.get("source") == "currency_partial" and keys == stash.keys() == split.keys()
                        and all(wallet.get(k, 0) == stash[k] + split[k] for k in keys)):
                    scope = dict(scope, scoped_bag=counts(split))
                else:
                    scope = dict(scope, confirmed=[])
            events.append((t, wallet, paired(audit, wallet), scope))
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


def covered(names, scope):
    """Which balances could this check establish, including unchanged zeroes?"""
    if not scope:
        return names
    names = names.difference(*(scope.get(k, ()) for k in ("held", "overlap", "manual", "deferred")))
    if scope["panel"] != "currency":
        return names.intersection(scope["confirmed"])
    if "paired_items" in scope and names:
        from stash_coverage import dedicated_page
        paired_items = set(scope["paired_items"])
        return {n for n in names if n in paired_items or not dedicated_page(n)}
    return names


def first_checks(initial, events, audits):
    """Each name needs its own session baseline. A price mark cannot supply one."""
    if initial is None:
        return {}  # The first recorded wallet is already the opening balance.
    remaining = set(initial)
    for _, wallet, bag, _ in events:
        remaining.update(wallet or {})
        remaining.update(bag or {})
    first = {}
    prior = initial
    for t, wallet, _, scope in events:
        if wallet is not None and t not in audits:
            # Explicit edits already enter performance at their own time. Don't
            # rebase untouched currencies when only one balance was edited.
            remaining.difference_update(k for k in prior.keys() | wallet.keys()
                                        if prior.get(k, 0) != wallet.get(k, 0))
        else:
            names = covered(remaining, scope)
            if scope and t in audits:
                names = names.intersection(audits[t].get("stash", {}))
            if names:
                first[t] = set(names)
                remaining.difference_update(names)
        if wallet is not None:
            prior = wallet
        if not remaining:
            break
    return first


def settled(movements, before, after, stamp, first=(), bag=None):
    """Move supported units to first sight. Leave the unexplained remainder at sync."""
    by_item = defaultdict(list)
    for m in movements:
        by_item[m["item"]].append(m)
    for item, group in by_item.items():
        actual = after.get(item, 0) - before.get(item, 0)
        total = sum(m["delta"] for m in group)
        # A previous session's total cannot contradict a change between two
        # comparable bag reads today. Earlier spending can mask a pickup.
        # Reject impossible opening stock and unsupported reversals.
        observed = (item in first and after.get(item, 0) >= total
                    and all(m["delta"] * total > 0 for m in group)
                    and (actual or (total > 0 and (bag or {}).get(item, 0) >= total)))
        supported = actual and (
            total == actual
            or (
                abs(total) < abs(actual) and all(m["delta"] * actual > 0 for m in group)
            )
        )
        if observed or supported:
            for m in group:
                yield dict(m, confirmed=stamp)


def add_context(s, trace):
    """Preserve continuity boundaries in both the desktop and exit-report readers."""
    if trace:
        try:
            data = json.loads(trace)
            if data.get("bag_items"):
                s["bag_items"] = counts(data["bag_items"])
            # Point sightings have their own UTC, and can arrive after the bag
            # closes. Only the location projection consumes these frames.
            if isinstance(data.get("bag_cells"), list):
                s["bag_cells"] = data["bag_cells"]
            if isinstance(data.get("inventory_v1"), list):
                s["inventory_v1"] = data["inventory_v1"]  # location evidence only
            if isinstance(data.get("inventory_probe_v1"), list):
                s["inventory_probe_v1"] = data["inventory_probe_v1"]
            if data.get("panels") is False or data.get("log") is False:
                s["unreliable"] = True
            kinds = {e["kind"] for e in data.get("events", [])}
            s.update(seed=data.get("seed"), login="login" in kinds, entry="entry" in kinds)
        except (ValueError, TypeError, KeyError, AttributeError):
            # A damaged boundary must not allow a bag comparison across characters.
            s["login"] = True
    return s


def replay(states, initial, events, *, live, first=None):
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
            settlement = scope.get("scoped_bag") if scope and scope.get("panel") == "currency_partial" else bag
            if wallet is not None and updated is not None and settlement is not None:
                if scope and moves:
                    confirmed = covered({m["item"] for m in moves}, scope)
                    keep = [m for m in moves if m["item"] not in confirmed]
                    moves = [m for m in moves if m["item"] in confirmed]
                yield from settled(moves, wallet, updated, stamp, (first or {}).get(stamp, ()), settlement)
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
        place = (s["code"], s["scene"], s.get("seed"))
        gap = last_end is not None and s["a"] > last_end
        last_end = s["b"]
        if gap or s["focus"] == "unobserved":
            previous = None
        if (s.get("entry") or place != zone or s["focus"] != "foreground"
                or s.get("unreliable") or map_scene(place[1])):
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
                exact = not interrupted and all(place[:2])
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
        previous, zone, interrupted = bag, place, bool(s.get("unreliable"))
        from_check = False
    if live:
        yield from moves


def matched_units(moves):
    by_time = defaultdict(Counter)
    for m in moves:
        by_time[m["confirmed"]][m["item"]] += m["delta"]
    return by_time


def residual(before, after, audit, matched, names):
    """Units left after first sightings and previously unseen stored stock."""
    opening = opening_credit(audit, matched)
    for name in sorted(names):
        n = after.get(name, 0) - before.get(name, 0) - matched[name] - opening.get(name, 0)
        if n:
            yield name, n


def for_session(db, receipts, states, start, end, live, *, between=None):
    """Reconcile each first check in units. Never invent a transaction time in a gap."""
    initial, events = anchors(db, receipts, start, end, states)
    audits = {t: a for t, _, a in receipts if a is not None and start <= t <= end}
    first = first_checks(initial, events, audits)
    # Even with no older ledger, two comparable bag observations can establish
    # an increase before the very first paired inventory row.
    base = {} if initial is None and events and events[0][2] is not None else initial
    moves = list(replay(states, base, events, live=live, first=first))
    if between is not None and first:
        matched = matched_units(moves)
        previous = initial
        for t, wallet, _, _ in events:
            current = previous if wallet is None else wallet
            if t in first:
                gap = dict(residual(previous, current, audits.get(t), matched[t], first[t]))
                if gap:
                    between[t] = gap
            previous = current
    return moves


def recent(folder, changes):
    """Include closed sessions crossing a rolling cutoff, but never carry estimates across sessions."""
    if not changes.session or not changes.receipts:
        return []
    with read_snapshot(folder / "observations.sqlite3") as db:
        return recent_in_snapshot(db, changes)


def recent_in_snapshot(db, changes):
    """Caller owns the read transaction shared with session time and gold."""
    if not changes.session or not changes.receipts:
        return []
    columns = {r[1] for r in db.execute("PRAGMA table_info(gold_states)")}
    trace = "trace" if "trace" in columns else "NULL"
    moves, between = [], {}
    # League performance also excludes older gaps. For older sessions only
    # replay through the last balance receipt, never the rest of that session.
    for row in db.execute("SELECT * FROM gold_sessions ORDER BY start"):
        live = row["ended"] is None and row["id"] == changes.session[0]
        seen = row["seen"] if "seen" in row.keys() else row["ended"]
        end = max(seen or row["start"], changes.receipts[-1][0]) if live else seen
        if end is None:
            continue
        if end < changes.starts["7 days"] and row["id"] != changes.session[0]:
            end = max((t for t, _, _ in changes.receipts if row["start"] <= t <= end), default=None)
            if end is None:
                continue
        # Preserve boundaries and panel evidence without decoding screenshots.
        states = list(
            map(
                lambda row: add_context(dict(row), row["trace"]),
                db.execute(
                    f"""
            SELECT start AS a, stop AS b, focus, wallet_state AS wallet, area AS code,
                   scene, panel, bag, {trace} AS trace FROM gold_states WHERE session=? AND start<=? ORDER BY start""",
                    (row["id"], end),
                ),
            )
        ) if "bag" in columns else []
        moves.extend(for_session(db, changes.receipts, states, row["start"], end, live, between=between))
    changes.between = between
    return moves


def performance(receipts, movements, between, *, start=-float("inf"), end=float("inf")):
    """One signed flow per observation plus only the in-session residual at sync."""
    moves = [dict(m) for m in movements if start <= m["t"] <= end
             and (m["confirmed"] is None or m["confirmed"] <= end)]
    matched = matched_units(moves)
    previous = None
    for t, wallet, audit in receipts:
        if start <= t <= end and previous is not None:
            names = (previous.keys() | wallet.keys()) - between.get(t, {}).keys()
            for name, n in residual(previous, wallet, audit, matched[t], names):
                moves.append(dict(t=t, item=name, delta=n, seen="Wallet check" if audit is not None else "Edit",
                                  area=None, scene=None, confirmed=t))
        previous = wallet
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
