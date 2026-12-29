"""Replay the existing wallet and bag evidence. No writes or trading inputs."""
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime
from hashlib import sha256
import json
import marshal
import math
from threading import Lock
from observation_snapshot import read_snapshot

from gold_activities import activity, map_scene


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
            parsed = json.loads(row["BalanceRead"])
            audit = parsed if isinstance(parsed, dict) else {"invalid": True}
        except (TypeError, ValueError):
            audit = {"invalid": True}  # Not an unaudited legacy observation.
    return datetime.fromisoformat(row["Timestamp"]).timestamp(), wallet, audit


def counts(data):
    if not isinstance(data, dict) or any(
        not k or not isinstance(v, int) or isinstance(v, bool) or v < 0
        for k, v in data.items()
    ):
        raise ValueError("Invalid currency counts")
    return {k: v for k, v in data.items() if v}


_PARTIAL = "currency_partial"
_EXCLUSIONS = ("held", "overlap", "deferred", "manual", "corrections", "bag_aliases", "blocked")


def _partial(audit, scope):
    # A warning is a presentation detail. Removing it cannot change custody.
    return (audit.get("source") == _PARTIAL or scope.get("panel") == _PARTIAL
            or "partial_at" in scope or "unidentified" in audit or "ownership_conflicts" in audit)


def _quantity(n):
    return type(n) is int and n >= 0


def _capture_time(at):
    if isinstance(at, str):
        try:
            value = datetime.fromisoformat(at)
            return value.timestamp() if value.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            return None
    if type(at) is int or (type(at) is float and math.isfinite(at)):
        return at
    return None


def _names(values):
    if not isinstance(values, (list, tuple, set, frozenset, dict)):
        return set()
    return {name for name in values if isinstance(name, str) and name}


def _exclusions(audit, scope):
    groups = [scope.get(key, ()) for key in _EXCLUSIONS]
    groups.extend((scope.get("unresolved", {}), audit.get("blocked", ()),
                   audit.get("ownership_conflicts", ())))
    if not all(isinstance(group, (list, tuple, set, frozenset, dict)) for group in groups):
        return None
    return set().union(*map(_names, groups))


def _page_at(scope, at):
    """A view clock, when recorded, names the original visit, not its last repeat."""
    panel = scope.get("panel")
    if panel not in ("currency", "essence", "ritual", "runes"):
        return False
    if "views" not in scope:
        return True
    views = scope["views"]
    view = views.get(panel) if isinstance(views, dict) else None
    return isinstance(view, dict) and _capture_time(at) is not None and view.get("at") == at


def receipt_evidence(audit, wallet):
    """Validate this receipt, independent of prices, prior holdings or the next visit.

    'splits' maps names to (bag, stash), including verified zeros. 'observed'
    also admits explicit legacy totals without location evidence. 'blocked'
    names fence a comparison even if no valid split survives. Other names are
    outside scope. These are observation facts, never authority to settle a trade.
    """
    if audit is None or (isinstance(audit, dict) and audit.keys() <= {"at", "opening", "before"}):
        names = _names(wallet)
        observed = {k for k in names if _quantity(wallet[k])}
        return dict(splits={}, blocked=names - observed, observed=observed)
    if not isinstance(audit, dict) or audit.get("invalid"):
        return dict(splits={}, blocked=_names(wallet), observed=set())

    raw = audit.get("coverage", {})
    scope = raw if isinstance(raw, dict) else {}
    panel = scope.get("panel")
    source = audit.get("source")
    partial = _partial(audit, scope)
    stash, bag = audit.get("stash"), audit.get("bag")
    confirmed = _names(scope.get("confirmed"))
    attempted = confirmed | _names(stash) | _names(bag)
    blocked = _exclusions(audit, scope)
    failed = dict(splits={}, blocked=attempted.union(blocked or ()), observed=set())
    if (blocked is None or not isinstance(raw, dict)
            or not isinstance(stash, dict) or not isinstance(bag, dict)
            or audit.get("partial_edit") or audit.get("unidentified", False) is not False):
        return failed

    # The older whole format recorded positive carried counts sparsely.
    # Projection receipts and modern views require both keys explicitly.
    legacy = not partial and "views" not in scope and "carried" not in audit
    at = audit.get("at")
    if partial:
        if source != _PARTIAL or panel != _PARTIAL or _capture_time(at) is None:
            return failed
        # Single-clock records have no independent timestamp. A modern receipt
        # cannot lose its comparison clock and fall back to that representation.
        if ("partial_at" in scope or "views" in scope or "unidentified" in audit
                or "last_clear" in audit) and scope.get("partial_at") != at:
            return failed
        from stash_coverage import dedicated_page
        views = scope.get("views", {})
        if not isinstance(views, dict):
            return failed
        for view in views.values():
            if not isinstance(view, dict) or not isinstance(view.get("stacks", {}), dict):
                return failed
            blocked.update(attempted.intersection(view.get("stacks", {})))
        blocked.update(attempted.intersection(_names(scope.get("portable"))))
        blocked.update(k for k in attempted if dedicated_page(k, scope=scope))
    elif audit.get("warnings"):
        return failed
    elif scope:
        if not _page_at(scope, at):
            return failed
        if source != panel and not (source is None and (panel == "currency" or legacy)):
            return failed
    elif not legacy or source in ("currency", "essence", "ritual", "runes", "partial_review"):
        return failed

    if scope and panel != "currency":
        blocked.update(attempted - confirmed)
    elif panel == "currency" and "paired_items" in scope:
        from stash_coverage import dedicated_page
        paired_items = _names(scope["paired_items"])
        blocked.update(k for k in attempted - paired_items if dedicated_page(k, scope=scope))

    splits = {}
    carried = audit.get("carried", bag)
    if not isinstance(carried, dict):
        return failed
    for name in attempted - blocked:
        default = 0 if legacy and (name in stash or name in bag) else None
        n, m = bag.get(name, default), stash.get(name, default)
        total = wallet.get(name, 0)
        carried_n = carried.get(name, 0)
        if all(map(_quantity, (n, m, total, carried_n))) and n + m == total and carried_n == n:
            splits[name] = n, m
        else:
            blocked.add(name)
    return dict(splits=splits, observed=set(splits), blocked=blocked)


class ReceiptTimeline:
    """Order a ledger stream by each asset's last supported capture, not write latency."""

    def __init__(self):
        self.latest = {}

    def observe(self, written, wallet, audit):
        proof = receipt_evidence(audit, wallet)
        # Legacy records without a capture clock establish evidence at the row.
        at = audit.get("at", written) if isinstance(audit, dict) else written
        captured = _capture_time(at)
        if captured is None or captured > written:
            rejected = proof["observed"].copy()  # Never seed the clock from a future claim.
        else:
            # An older capture cannot override a newer one. A repeated instant
            # adds no freshness, even when both quantities are identical.
            rejected = {k for k in proof["observed"] if k in self.latest and captured <= self.latest[k]}
        # Keep every attempted comparison as a boundary. Silently skipping a
        # duplicate could reopen a location inference across the rejected row.
        proof["blocked"].update(rejected)
        proof["observed"].difference_update(rejected)
        for k in rejected:
            proof["splits"].pop(k, None)
        for k in proof["observed"]:
            self.latest[k] = captured
        return proof


def _whole_bag(audit, proof):
    if not proof["splits"] or _partial(audit, audit.get("coverage", {})):
        return None
    if audit["bag"].keys() | audit["stash"].keys() != proof["splits"].keys():
        return None
    # A dedicated page also records unrelated bag stacks, without measuring
    # those items' stash balances. They belong only to the original whole bag.
    try:
        return counts(audit.get("carried", audit["bag"]))
    except ValueError:
        return None


def paired(audit, wallet):
    """Only an intact whole observation can supply a bag subtraction baseline."""
    return _whole_bag(audit, receipt_evidence(audit, wallet))


def _attach_visible(scope, audit, bag, written, after):
    """Expose one visit's proven location minima, never a substitute split."""
    # Only a derived scope is returned. Persisted fields of these names have
    # no authority, even on an otherwise valid whole checkpoint.
    scope.pop("visible_at", None)
    scope.pop("visible", None)
    if not audit or scope.get("invalid"):
        return
    page = audit.get("coverage")
    if not isinstance(page, dict) or page.get("panel") != scope.get("panel"):
        return
    partial = scope.get("panel") == _PARTIAL
    if not partial and (not page.get("held") or bag is None):
        return
    attempted = set()
    if partial:
        # A wildcard legitimately blocks all totals but can accompany valid
        # visible stacks. A contradictory exact claim cannot become a minimum.
        if (not isinstance(audit.get("bag"), dict) or not isinstance(audit.get("stash"), dict)
                or type(audit.get("unidentified")) is not bool or _exclusions(audit, page) is None):
            return
        attempted = audit["bag"].keys() | audit["stash"].keys()
        if audit["unidentified"] and (attempted or page.get("confirmed")):
            return
    from wallet_scope import visible_minimums
    items = visible_minimums(audit, written=written, after=after)
    for k in attempted | _names(audit.get("ownership_conflicts")) | _names(page.get("overlap")):
        items.pop(k, None)
    if not partial:
        # A stored carried bag is independent of the page cache. A disagreement
        # on a held item's location cannot be used to associate a later change.
        items = {k: v for k, v in items.items() if bag.get(k) == v.bag}
    if items:
        scope["visible_at"] = _capture_time(audit["at"])
        scope["visible"] = {
            "stash": {k: v.stash for k, v in items.items() if v.stash},
            "bag": {k: v.bag for k, v in items.items() if v.bag},
        }


def _rechecked(totals, check, receipt):
    """Recover the per-item total of a quantity-neutral visit for location only.

    A later receipt links its saved BEFORE amounts to the last confirmation
    of the same visit. The split belongs to its first capture. Neither the
    preceding ledger alone nor a later balance minus a gain proves a split.
    """
    at, _, bag, scope, visit = check
    written, _, _, closing, audit = receipt
    if (totals is None or bag is None or not visit or not scope or not closing
            or not isinstance(audit.get("before"), dict)):
        return {}
    # One bad item can narrow a whole receipt to a scoped split. Its
    # original producer still determines which confirmation clock it used.
    page = audit.get("coverage")
    if not isinstance(page, dict):
        return {}
    partial = _partial(audit, page)
    confirmed = visit["confirmed"]
    captured = _capture_time(audit.get("at"))
    link = _capture_time(audit.get("last_clear" if partial else "beforeAt"))
    if (link != confirmed or captured is None or not at <= confirmed < captured <= written
            or scope.get("panel") != ("currency" if partial else page.get("panel"))):
        return {}
    before = audit["before"]
    # A whole currency page can cover names outside the receipt's actual
    # comparison. Require an explicit comparison for this particular name.
    names = set(before).intersection(_names(audit.get("stash")))
    names = covered(covered(names, scope), closing)
    return {k: before[k] for k in names if _quantity(before[k])
            and before[k] == totals.get(k, 0) and bag.get(k, 0) <= before[k]}


def anchors(db, receipts, start, end, states):
    """Join even unchanged checks to the last ledger quantities. Old checks have no split."""
    events = []
    audited = set()
    initial = None
    timeline = ReceiptTimeline()
    earlier = []
    for t, wallet, audit in receipts:
        if t < start:
            initial = wallet
            earlier.append((t, wallet, audit))
        elif t <= end:
            # Only a capture overlapping the previous ledger history needs
            # that history decoded. Ordinary session reads are already newer.
            record = audit if isinstance(audit, dict) else {}
            captured = _capture_time(record.get("at", t))
            if earlier and captured is not None and captured <= earlier[-1][0]:
                for row in earlier:
                    timeline.observe(*row)
                earlier.clear()
            proof = timeline.observe(t, wallet, audit)
            bag = _whole_bag(audit, proof)
            scope = record.get("coverage")
            if not isinstance(scope, dict):
                scope = None
            if _partial(record, scope or {}) or (bag is None and (proof["blocked"] or proof["splits"])):
                # Carry failed attempts separately even when every split failed.
                # Do not trust a projected scoped_bag supplied in persisted input.
                scope = dict(panel=_PARTIAL, confirmed=sorted(proof["splits"]),
                             blocked=sorted(proof["blocked"]),
                             scoped_bag={k: n for k, (n, _) in proof["splits"].items() if n})
            elif scope and bag is not None:
                scope = dict(scope, blocked=sorted(proof["blocked"]))
            elif scope:
                scope = None
            events.append((t, wallet, bag, scope, record))
            if isinstance(record.get("at"), str) and captured is not None and captured <= t:
                audited.add(record["at"])
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='currency_checks'"
    ).fetchone():
        columns = {r[1] for r in db.execute("PRAGMA table_info(currency_checks)")}
        split = "bag" if "bag" in columns else "NULL"
        field = "coverage" if "coverage" in columns else "NULL"
        last = "confirmed_utc" if "confirmed_utc" in columns else "first_utc"
        for at, raw, coverage, confirmed in db.execute(
                f"SELECT first_utc,{split},{field},{last} FROM currency_checks"):
            t = datetime.fromisoformat(at).timestamp()
            if at in audited or not start <= t <= end:
                continue
            # Unchanged checks store only whole bags. They cannot authenticate
            # a partial split, even if a corrupt row contains a projected one.
            try:
                scope = json.loads(coverage) if coverage else None
                if scope:
                    if not isinstance(scope, dict):
                        raise ValueError("Invalid coverage")
                    exclusions = _exclusions({}, scope)
                    if _partial({}, scope) or not _page_at(scope, at) or exclusions is None:
                        raise ValueError("Invalid checkpoint")
                    scope = dict(scope, blocked=sorted(exclusions))
                bag = counts(json.loads(raw)) if raw else None
            except (ValueError, TypeError):
                # Keep the failed comparison in sequence. No implied empty bag
                # or substitution from the recording for a damaged checkpoint.
                events.append((t, None, None, dict(panel="currency", invalid=True), {}))
                continue
            if bag is None:
                # Before split persistence only trust a stash observation covering that instant.
                for s in states:
                    if s["a"] <= t < s["b"] and s.get("bag"):
                        view = json.loads(s["bag"])
                        if view["stash"]:
                            bag = counts(view["counts"])
                        break
            record = {}
            checked = _capture_time(confirmed)
            if scope and raw and checked is not None and checked >= t:
                record = dict(at=at, source=scope["panel"], coverage=scope, confirmed=checked)
            events.append((t, None, bag, scope, record))

    # Repeated checks keep their original capture time. Apply the visit fence
    # across both streams (including edits), without changing exact coverage.
    result = []
    after = start
    prior = initial
    previous = None
    for event in sorted(events, key=lambda e: e[0]):
        t, wallet, bag, scope, record = event
        if scope:
            scope.pop("rechecked", None)  # Derived proof is never a persisted input.
        if wallet is not None:
            if previous and previous[1] is None:
                proof = _rechecked(prior, previous, event)
                if proof:
                    previous[3]["rechecked"] = proof
            prior = wallet
        previous = event
        if scope:
            _attach_visible(scope, record, bag, t, after)
        captured = _capture_time(record.get("at", t))
        if captured is not None and after < captured <= t:
            after = captured
        result.append((t, wallet, bag, scope))
    return initial, result


def repeated_booking(previous, row):
    """A consecutive copy retains evidence but cannot consume the same credit twice."""
    t, wallet, audit = row
    if previous[1] != wallet or previous[2] != audit:
        return False
    # At a later write the identical evidence must include a source clock.
    return t == previous[0] or (isinstance(audit, dict) and _capture_time(audit.get("at")) is not None)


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
    names = names.difference(*(scope.get(k, ()) for k in _EXCLUSIONS))
    if scope.get("panel") != "currency":
        return names.intersection(scope.get("confirmed", ()))
    if "paired_items" in scope and names:
        from stash_coverage import dedicated_page
        paired_items = set(scope["paired_items"])
        return {n for n in names if n in paired_items or not dedicated_page(n, scope=scope)}
    return names


def first_checks(initial, events, audits):
    """Each name needs its own session baseline. A price mark cannot supply one."""
    # The ledger is sparse. Even the first ever row can cover only part of
    # the wallet. Retire a name on its own check (including a checked zero),
    # not because a neighbouring stack established the first ledger row.
    remaining = set(initial or ())
    for _, wallet, bag, _ in events:
        remaining.update(wallet or {})
        remaining.update(bag or {})
    first = {}
    prior = initial or {}
    for t, wallet, _, scope in events:
        if scope and scope.get("invalid"):
            continue
        if wallet is not None and t not in audits:
            # Explicit edits already enter performance at their own time. Don't
            # rebase untouched currencies when only one balance was edited.
            remaining.difference_update(k for k in prior.keys() | wallet.keys()
                                        if prior.get(k, 0) != wallet.get(k, 0))
        else:
            names = covered(remaining, scope)
            if wallet is None and not scope:
                # An old unchanged checkpoint has no list of checked slots.
                # It can repeat known holdings, not prove new names were empty.
                names = names.intersection(prior)
            elif wallet is not None and t in audits:
                # A legacy total establishes its named holdings. Missing
                # columns (and invalid audits) don't establish empty slots.
                if scope:
                    names = names.intersection(_names(audits[t].get("stash")))
                else:
                    names = names.intersection(receipt_evidence(audits[t], wallet)["observed"])
            if names:
                first[t] = set(names)
                remaining.difference_update(names)
        if wallet is not None:
            prior = wallet
        if not remaining:
            break
    return first


def _separate_legs(group, opening, proof, tabs):
    """Can a map gain and a separate use of stock explain both directions?

    The tab readings are minima. They can corroborate bag changes, never
    supply a debit, a missing split, a wallet endpoint or a pickup by themselves.
    """
    if not tabs or len(proof) != len(group):
        return False
    gaining = group[0]["delta"] > 0
    turn = next(i for i, m in enumerate(group) if (m["delta"] > 0) != gaining)
    pivot = opening + sum(m["delta"] for m in group[:turn])
    left, right = group[turn - 1]["t"], group[turn]["t"]
    # Require separate storage evidence between the two legs, fresh after
    # any intervening market access. Do not resolve competing quantities.
    middle = [(at, n) for at, n in tabs if left < at < right]
    if (not middle or pivot <= 0 or any(n != pivot for at, n in middle)
            or middle[-1][0] <= proof[turn][1]):
        return False
    # Both legs must have their own coherent baseline. A withdrawal
    # followed by a smaller bag is not itself evidence of consumption.
    for lo, hi, stock in ((0, turn, opening), (turn, len(group), pivot)):
        gaining = group[lo]["delta"] > 0
        kind = activity(group[lo]["area"])
        allowed = {"map", "unique map", "tower", "campaign area"} if gaining else {"town", "hideout"}
        if kind not in allowed:
            return False
        carried = 0 if gaining else stock
        for i in range(lo, hi):
            m = group[i]
            if (m["area"] != group[lo]["area"] or (m["delta"] > 0) != gaining
                    or proof[i][0] != carried):
                return False
            carried += m["delta"]
    return True


def settled(movements, before, after, stamp, first=(), bag=None, *, proof=None, tabs=None):
    """Move supported units to first sight. Live candidates have no receipt yet."""
    by_item = defaultdict(list)
    for m in movements:
        by_item[m["item"]].append(m)
    for item, group in by_item.items():
        total = sum(m["delta"] for m in group)
        opening = before.get(item, 0)
        one_way = all(m["delta"] * total > 0 for m in group)
        if stamp is not None:
            actual = after.get(item, 0) - opening
            # A previous session's total cannot contradict a change between
            # comparable bag reads today. Earlier spending can mask a pickup.
            observed = (item in first and after.get(item, 0) >= total and one_way
                        and (actual or (total > 0 and (bag or {}).get(item, 0) >= total)))
            if not (observed or total == actual or
                    (one_way and total * actual > 0 and abs(total) < abs(actual))):
                continue  # performance() will retain the wallet residual

        if not one_way and (not total or item in first or not _separate_legs(
                group, opening, (proof or {}).get(item, ()), (tabs or {}).get(item, ()))):
            # The raw bag changes are still available in bag_movements().
            # A net match alone cannot confirm their timing, origin or gross.
            if total:
                yield dict(t=stamp if stamp is not None else group[-1]["t"],
                           item=item, delta=total, confirmed=stamp, net_only=True,
                           seen="Wallet check" if stamp is not None else "Bag net",
                           area=None, scene=None)
            continue
        for m in group:
            yield dict(m, confirmed=stamp)


def add_context(s, trace):
    """Preserve continuity boundaries in both the desktop and exit-report readers."""
    if trace:
        try:
            data = json.loads(trace)
            if data.get("bag_items"):
                # An optional lower bound, never a complete bag comparison.
                items = data["bag_items"]
                if isinstance(items, dict):
                    good = {k: n for k, n in items.items() if k and _quantity(n) and n}
                    if good:
                        s["bag_items"] = good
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
    paired_scope = None
    interrupted = False
    moves = []
    window = 0
    recovery = {}
    pending = Counter()
    proof, tabs = defaultdict(list), defaultdict(list)
    market = -float("inf")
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
                    # A change already booked in the wallet cannot also remain
                    # provisional when its own split failed validation.
                    keep = [m for m in moves if m["item"] not in confirmed
                            and wallet.get(m["item"], 0) == updated.get(m["item"], 0)]
                    moves = [m for m in moves if m["item"] in confirmed]
                yield from settled(moves, wallet, updated, stamp, (first or {}).get(stamp, ()),
                                   settlement, proof=proof, tabs=tabs)
            kept = {m["item"] for m in keep}
            for k in proof.keys() - kept:
                del proof[k]
                tabs.pop(k, None)
            if kept and scope and scope.get("visible") and scope.get("visible_at") is not None:
                at, visible = scope["visible_at"], scope["visible"]
                for k in kept.intersection(visible["stash"].keys() | visible["bag"].keys()):
                    n = visible["stash"].get(k) if k not in visible["bag"] else None
                    tabs[k].append((at, n))
            moves = keep
            pending.clear()
            for m in moves:
                pending[m["item"]] += m["delta"]
            wallet = updated
            previous = bag if wallet is not None else None
            paired_scope = (scope or {}) if previous is not None else None
            zone = None
            interrupted = True
            event = next(queue, None)
        if s is None:
            break
        if s.get("login"):
            # A new login may expose another bag. Neither bag is a transfer receipt.
            moves.clear()
            proof.clear()
            tabs.clear()
            pending.clear()
            previous = None
            paired_scope = None
        place = (s["code"], s["scene"], s.get("seed"))
        gap = last_end is not None and s["a"] > last_end
        last_end = s["b"]
        if gap or s["focus"] == "unobserved":
            previous = None
        if (s.get("entry") or place != zone or s["focus"] != "foreground"
                or s.get("unreliable") or map_scene(place[1])):
            interrupted = True
        view = json.loads(s["bag"]) if s.get("bag") else None
        if s["panel"] in ("exchange", "market", "merchant", "purchase", "buyback"):
            market = s["a"]
        if s["panel"] not in (None, "map") or (view and view["stash"]):
            if (
                paired_scope is not None
                and view
                and view["stash"]
                and s["panel"] in (None, "stash")
                and counts(view["counts"]) == previous
            ):
                continue
            previous = None
            paired_scope = None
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
        if previous is None or paired_scope is not None:
            # Comparisons after a panel, gap or receipt cannot retract a
            # pickup in a different bag window (possibly still awaiting sync).
            window = len(moves)
            recovery.clear()
        if previous is not None:
            names = previous.keys() | bag.keys()
            if paired_scope is not None:
                # A matching stash echo need not be the last frame before a
                # withdrawal. A held stack (even one with no ledger entry)
                # can reappear in the first standalone bag. Rebase that name
                # only. A second standalone read can still show real pickups.
                names = covered(names, paired_scope)
                if paired_scope.get("views"):
                    # With a measured split, a drop can be a deposit and
                    # stored units can explain an increase. Wait for an
                    # exact total rather than guessing either delta.
                    names = {k for k in names if bag.get(k, 0) > previous.get(k, 0)
                             and wallet.get(k, 0) == previous.get(k, 0)}
                else:
                    # Legacy checks lack page coverage. Keep their existing
                    # count guard, applied independently to each name.
                    names = {k for k in names if previous.get(k, 0) <= wallet.get(k, 0) + pending[k]}
            for name in sorted(names):
                prior = previous.get(name, 0)
                current = bag.get(name, 0)
                if name in recovery:
                    # A partial rebound proves neither a pickup nor a spend.
                    if current < recovery[name]:
                        continue
                    prior = recovery.pop(name)
                delta = current - prior
                if not delta:
                    continue
                if wallet.get(name, 0) + pending[name] + delta < 0:
                    # The fall exceeds recorded stock. It cannot fund a debit,
                    # but contradicts the provisional rise in this same bag.
                    # Roll this item back to its first comparable count. A
                    # rebound to that count is not a fresh pickup.
                    for i in range(len(moves) - 1, window - 1, -1):
                        if moves[i]["item"] == name:
                            prior, _ = proof[name].pop()
                            pending[name] -= moves.pop(i)["delta"]
                    recovery[name] = prior
                    continue
                pending[name] += delta
                proof[name].append((prior, market))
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
        paired_scope = None
    if live and moves:
        yield from settled(moves, wallet, None, None, proof=proof, tabs=tabs)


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
    # Standalone bag changes can precede even the first *partial* check.
    # Start the comparison, not a zero wallet observation. Only confirmed
    # splits can settle a change, and held names keep their pending evidence.
    base = initial
    if initial is None and events:
        _, _, bag, scope = events[0]
        if bag is not None or (scope and scope.get("panel") == _PARTIAL):
            base = {}
    moves = list(replay(states, base, events, live=live, first=first))
    if between is not None and first:
        matched = matched_units(moves)
        previous, last = initial, None
        for t, wallet, _, _ in events:
            current = previous if wallet is None else wallet
            # First-check credits are keyed by confirmation time. A duplicate
            # anchor must not turn the same matched units into a session gap.
            # No residual to explain on the first ever row itself. Names
            # still held there may have their first check on a later row.
            if previous is not None and t in first and (t != last or previous != current):
                gap = dict(residual(previous, current, audits.get(t), matched[t], first[t]))
                if gap:
                    between[t] = gap
            previous, last = current, t
    return moves


def recent(folder, changes):
    """Include closed sessions crossing a rolling cutoff, but never carry estimates across sessions."""
    if not changes.session or not changes.receipts:
        return []
    with read_snapshot(folder / "observations.sqlite3") as db:
        return recent_in_snapshot(db, changes)


# Only memoize parsing, never inventory state or a financial result. Re-read
# every projected column on the detached snapshot, including the previous
# tail. A deferred trace can replace a row without changing either timestamp.
_TRACE_ROWS = 256
_TRACE_BLOCKS = 1024
_contexts = OrderedDict()
_context_lock = Lock()


def _continuity(session, rows):
    """The four trace fields read by replay(). Keep raw evidence out of the cache."""
    decoder = add_context
    start = rows[0][0]
    key = (session, start)
    traces = tuple(row[-1] for row in rows)
    # Type/length-framed, ordered, process-local input. No deserialization.
    digest = sha256(marshal.dumps(traces, 2)).digest()
    with _context_lock:
        saved = _contexts.get(key)
        if saved is not None and saved[0] is decoder and saved[1] == digest:
            _contexts.move_to_end(key)
            return saved[2]

    result = []
    intern = {}  # Usually only a few combinations per block, even with busy telemetry.
    reusable = True
    for trace in traces:
        s = decoder({}, trace)
        seed = s.get("seed")
        flags = seed, s.get("login"), s.get("entry"), s.get("unreliable")
        # Nonstandard seeds still participate in this replay. Don't retain
        # mutable or oversized values. Never lock while decoding.
        if seed is not None and (not isinstance(seed, str) or len(seed) > 64):
            reusable = False
        result.append(intern.setdefault(flags, flags) if reusable else flags)
    facts = tuple(result)
    if reusable:
        with _context_lock:
            # Sessions are scanned oldest first. When the league outgrows
            # the cache, don't evict the entire warm tail on every pass.
            if len(_contexts) >= _TRACE_BLOCKS and key not in _contexts:
                _, oldest = next(iter(_contexts))
                if start < oldest:
                    return facts
                _contexts.popitem(last=False)
            _contexts[key] = decoder, digest, facts
            _contexts.move_to_end(key)
    return facts


def _wallet_states(db, session, end, trace):
    # Without a bag sample there is no bag movement or legacy stash echo.
    # Still run anchors and first-check accounting even for an empty list.
    if not db.execute(
        "SELECT 1 FROM gold_states WHERE session=? AND start<=? AND bag IS NOT NULL LIMIT 1",
        (session, end),
    ).fetchone():
        return
    cursor = db.execute(
        f"""SELECT start, stop, focus, wallet_state, area, scene, panel, bag, {trace}
            FROM gold_states WHERE session=? AND start<=? ORDER BY start""",
        (session, end),
    )
    cursor.row_factory = None
    while rows := cursor.fetchmany(_TRACE_ROWS):
        for row, facts in zip(rows, _continuity(session, rows), strict=True):
            a, b, focus, wallet, code, scene, panel, bag, _ = row
            seed, login, entry, unreliable = facts
            yield dict(a=a, b=b, focus=focus, wallet=wallet, code=code, scene=scene,
                       panel=panel, bag=bag, seed=seed, login=login, entry=entry, unreliable=unreliable)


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
        states = list(_wallet_states(db, row["id"], end, trace)) if "bag" in columns else []
        moves.extend(for_session(db, changes.receipts, states, row["start"], end, live, between=between))
    changes.between = between
    return moves


def performance(receipts, movements, between, *, start=-float("inf"), end=float("inf")):
    """One signed flow per observation plus only the in-session residual at sync."""
    moves = [dict(m) for m in movements if start <= m["t"] <= end
             and (m["confirmed"] is None or m["confirmed"] <= end)]
    matched = matched_units(moves)
    previous = None
    for row in receipts:
        t, wallet, audit = row
        if start <= t <= end and previous is not None and not repeated_booking(previous, row):
            before = previous[1]
            names = (before.keys() | wallet.keys()) - between.get(t, {}).keys()
            for name, n in residual(before, wallet, audit, matched[t], names):
                moves.append(dict(t=t, item=name, delta=n, seen="Wallet check" if audit is not None else "Edit",
                                  area=None, scene=None, confirmed=t))
        previous = row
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
