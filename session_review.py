"""Rebuild one private, offline review from the existing observer and ascan ledgers."""
from bisect import bisect_left, bisect_right
from collections import Counter
import csv
from datetime import datetime
import json
import math
from pathlib import Path
import re
import sqlite3

from archive_wire import atomic
import area_evidence
from gold_activities import activity, map_scene
from gold_sessions import iso
import wealth
import inventory_value
import historical_analysis
import gold_coverage
import gold_returns
import session_eligibility
import session_performance


HUBS = {"town", "hideout"}
PANEL_NAMES = {
    "vendor": "Vendor",
    "market": "Item market",
    "merchant": "Merchant",
    "purchase": "Merchant purchase window",
    "buyback": "Buyback",
    "exchange": "Exchange",
    "stash": "Stash",
    "map": "Act map",
}


def epoch(stamp):
    value = datetime.fromisoformat(stamp)
    if value.tzinfo is None:
        raise ValueError("Missing UTC offset")
    return value.timestamp()


def observed_states(rows, start, end):
    """Keep already delivered late frames on a final zero-duration heartbeat.

    The recorder publishes a new tick before it accrues time. Only the
    evidence list may be carried back, and only across a verified boundary.
    The probe index validates source UTC and seed independently.
    """
    spans = list(timeline(rows, start, end))
    if not spans or not rows or rows[-1]["start"] != end or rows[-1]["stop"] != end:
        return spans
    last, tail = spans[-1], rows[-1]
    if tail["focus"] != "foreground" or last["focus"] != "foreground":
        return spans
    context = inventory_value.add_context({}, tail.get("trace"))
    if (context.get("inventory_probe_v1") and not context.get("login")
            and not context.get("entry") and not context.get("unreliable")
            and tail["area"] == last["code"] and context.get("seed") == last.get("seed")):
        last.setdefault("inventory_probe_v1", []).extend(context["inventory_probe_v1"])
    return spans


def timeline(rows, start, end):
    """Complete a half-open partition, including time before the first heartbeat."""
    cursor = start
    for row in rows:
        a, b = max(start, row["start"]), min(end, row["stop"])
        if b <= a:
            continue
        if a < cursor:
            raise ValueError("Overlapping observation intervals")
        if a > cursor:
            yield gap(cursor, a)
        cursor = b
        code, scene = row["area"] or "", row["scene"] or ""
        panel, number = None, None
        if row["focus"] == "foreground":
            panel = row.get("panel")
            if map_scene(scene):
                panel = "map"
            if panel == "map":
                number = row.get("map_gold")
        span = dict(
            a=a,
            b=b,
            focus=row["focus"],
            wallet=row["wallet_state"],
            code=code,
            scene=scene,
            kind=activity(code),
            panel=panel,
            number=number,
        )
        if row.get("trace"):
            inventory_value.add_context(span, row["trace"])
            span["level"] = row.get("level")
        if row.get("bag") and span["focus"] == "foreground" and span["wallet"] == "visible":
            span["bag"] = row["bag"]
        yield span
    if end > cursor:
        yield gap(cursor, end)


def gap(a, b):
    return dict(
        a=a,
        b=b,
        focus="unobserved",
        wallet="unknown",
        code="",
        scene="",
        kind="unknown",
        panel=None,
        number=None,
    )


def map_segments(spans):
    """Keep counter movements local to one continuously observable map visit."""
    results = []
    prev = None
    for s in spans:
        if s["number"] is None:
            prev = None
            continue
        if (
            prev
            and prev["code"] == s["code"]
            and prev["scene"] == s["scene"]
            and prev["number"] != s["number"]
        ):
            results.append([s["a"], prev["number"], s["number"]])
        prev = s
    return results


def annotate(row, a, b, spans):
    """Classify a balance difference once. A place or screen alone cannot prove a transaction."""
    net = row["net"]
    active = [s for s in spans if s["focus"] == "foreground"]
    panels = list(dict.fromkeys(s["panel"] for s in active if s["panel"]))
    zones = list(
        dict.fromkeys([s["code"] for s in spans if s["code"]] + [row["area"] or ""])
    )
    scenes = list(dict.fromkeys(s["scene"] for s in active if s["scene"]))
    kind = activity(row["area"])
    crossed = json.loads(row["crossed_areas"] or "[]")
    mixed = row["context"] == "mixed" or len(zones) > 1 or bool(crossed)
    away = row["visibility"] == "interrupted" or any(
        s["focus"] != "foreground" for s in spans
    )
    movement = map_segments(spans)
    if "map" in panels:
        label = "Act map overlap"
    elif mixed:
        label = "Transition"
    elif away or not active:
        label = "Interrupted"
    elif len(panels) == 1 and panels[0] in PANEL_NAMES:
        label = PANEL_NAMES[panels[0]] + " visible"
    elif len(panels) > 1:
        label = "Multiple panels"
    elif kind in HUBS:
        label = kind.title() + " · unresolved"
    elif kind in ("unknown", "other area"):
        label = "Unresolved"
    elif kind == "conquerors":
        label = "Conquerors mission"
    else:
        label = "Field interval"
    return dict(
        seq=row["seq"],
        a=a,
        b=b,
        net=net,
        balance=row["balance"],
        place=row["scene"] or row["area"] or "Unknown",
        code=row["area"],
        kind=kind,
        path=scenes,
        zones=zones,
        mixed=mixed,
        away=away,
        visibility=row["visibility"],
        panels=panels,
        movement=movement,
        label=label,
        trade=None,
    )


def differences(rows, states):
    stops = [s["b"] for s in states]
    starts = [s["a"] for s in states]
    for row in rows:
        if not row["net"]:
            continue
        a, b = epoch(row["previous_utc"]), epoch(row["observed_utc"])
        if b < a:
            raise ValueError("Reversed wallet interval")
        yield annotate(
            row, a, b, states[bisect_right(stops, a) : bisect_left(starts, b)]
        )


def match_trades(changes, trades, session):
    """Exact evidence only. Reject conflicting claims and check both sides of settled fees."""
    index = {(c["b"], c["balance"], c["net"]): c for c in changes}
    groups = []
    claims = Counter()
    for r in trades:
        if not r.get("Evidence") or not r.get("ScanID"):
            continue
        evidence = json.loads(r["Evidence"])
        if not isinstance(evidence, dict):
            continue
        gold = [v for v in evidence.get("gold", []) if v["net"]]
        if not gold or any(v["segment"] != session for v in gold):
            continue
        keys = [(epoch(v["observed_utc"]), v["balance"], v["net"]) for v in gold]
        claims.update(keys)
        groups.append((r, keys))
    for r, keys in groups:
        if any(k not in index or claims[k] != 1 for k in keys):
            continue
        group = [index[k] for k in keys]
        if any(
            c["mixed"] or c["kind"] not in HUBS or set(c["panels"]) - {"exchange"}
            for c in group
        ):
            continue
        paid = -sum(min(c["net"], 0) for c in group)
        returned = sum(max(c["net"], 0) for c in group)
        if r["Status"] in ("Matched", "Verified") and [
            r.get(k) for k in ("Charged", "Refunded", "ActualGold")
        ] == [str(paid), str(returned), str(paid - returned)]:
            label = "Trade log match"
        elif r["Status"] == "Review":
            label = "Trade under review"
        else:
            continue
        for c in group:
            c.update(label=label, trade=f"Scan {r['ScanID']} · {r['Status']}")


def vendor_runs(changes):
    """A hypothesis only. Never change the underlying observations or the trade log."""
    previous = None
    for c in changes:
        if (
            c["net"] <= 0
            or c["kind"] not in HUBS
            or c["mixed"]
            or c["away"]
            or c["trade"]
            or set(c["panels"]) - {"vendor"}
        ):
            previous = None
            continue
        if previous and c["code"] == previous["code"] and c["b"] - previous["b"] <= 6:
            for item in (previous, c):
                if not item["panels"]:
                    item["label"] = "Possible sales"
        previous = c


def stretches(states, changes, markers):
    """Preserve every focus boundary. A quiet wallet does not measure input or movement."""
    groups = []
    for s in states:
        if not groups or (s["focus"], s["code"]) != (
            groups[-1][0]["focus"],
            groups[-1][0]["code"],
        ):
            groups.append([])
        groups[-1].append(s)
    times = [c["b"] for c in changes]
    mark_times = [m["t"] for m in markers]
    for group in groups:
        first = group[0]
        a, b = first["a"], group[-1]["b"]
        visible = views = run = 0
        panels = Counter()
        for s in group:
            length = s["b"] - s["a"]
            if s["wallet"] == "visible" and s["focus"] == "foreground":
                visible += length
                run += length
            else:
                views += run >= 2
                run = 0
            if s["panel"]:
                panels[PANEL_NAMES[s["panel"]]] += length
        views += run >= 2
        right = bisect_right if group is groups[-1] else bisect_left
        i, j = bisect_left(times, a), right(times, b)
        m, n = bisect_left(mark_times, a), right(mark_times, b)
        scene = next(
            (s["scene"] for s in group if s["scene"] and s["panel"] != "map"), ""
        )
        yield dict(
            a=a,
            b=b,
            focus=first["focus"],
            kind=first["kind"],
            place=scene or first["code"] or "Unknown",
            code=first["code"],
            panels=panels,
            visible=visible,
            views=views,
            count=j - i,
            marks=n - m,
            partial=any(s["wallet"] == "legacy" for s in group),
        )


def csv_rows(path):
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for item in csv.DictReader(stream, strict=True):
                if None in item or None in item.values():
                    raise ValueError("Incomplete row")
                yield item


def fixed_prices(folder, rows, history, wallets, prices=None):
    """Use only the precise closing reference and scan recorded in this session."""
    last = rows[-1]
    ref = {}
    if stamp := last["ReferenceUTC"]:
        ref, found = wealth.latest_reference(folder, datetime.fromisoformat(stamp))
        if found != stamp:
            return None
    rates = {}
    if scan := last["ScanID"]:
        sources = [
            r
            for r in history
            if r["ScanID"] == scan
            and r["Event"] in ("Scan", "Replay")
            and epoch(r["Timestamp"]) <= epoch(last["Timestamp"])
        ]
        if len(sources) != 1:
            return None
        path = (
            folder / "live" / "robust_rates_log.csv"
            if sources[0]["Event"] == "Scan"
            else folder / "replays" / f"scan_{int(scan):06d}" / "rates.csv"
        )
        rates = wealth.read_rates(path, scan)
    values = [wealth.value_wallet(w or {wealth.DIV: 0}, ref, rates) for w in wallets]
    if (
        any(v["missing"] for v in values)
        or not last["TotalDiv"]
        or not math.isclose(
            values[-1]["TotalDiv"], float(last["TotalDiv"]), abs_tol=1e-9
        )
    ):
        return None
    if prices is not None:
        prices.update(values[-1]["rates"])
    return [v["TotalDiv"] for v in values]


BAD_DATA = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    csv.Error,
    OverflowError,
)


def sightings(path):
    """Optional offline video observations. No footage, transcription or live manual tagging required."""
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding="utf-8-sig"))
    result = []
    for r in rows:
        drop, seen = epoch(r["drop"]), epoch(r["in_bag"])
        if (
            seen < drop
            or not isinstance(r["count"], int)
            or isinstance(r["count"], bool)
            or r["count"] <= 0
            or not all(
                isinstance(r[k], str) and r[k] for k in ("scene", "item", "source")
            )
        ):
            raise ValueError("Invalid sighting")
        result.append(
            dict(
                drop=drop,
                seen=seen,
                scene=r["scene"],
                item=r["item"],
                count=r["count"],
                source=r["source"],
            )
        )
    return result


def locate(marker, audit, lower, states, evidence):
    """Bound changes by holdings observations. Price refreshes never move the lower bound."""
    observed = epoch(audit["at"]) if audit.get("at") else marker["t"]
    if audit.get("beforeAt"):
        lower = max(lower, epoch(audit["beforeAt"]))
    if not lower < observed <= marker["t"]:
        return
    spans = [s for s in states if s["b"] > lower and s["a"] < observed]
    names = {
        s["code"]: s["scene"]
        for s in spans
        if s["focus"] == "foreground" and s["scene"] and s["panel"] != "map"
    }
    candidates = list(
        dict.fromkeys(
            s["scene"] or names.get(s["code"]) or s["code"] or "Unknown"
            for s in spans
            if s["focus"] == "foreground"
        )
    )
    if any(s["focus"] != "foreground" for s in spans):
        candidates.append("Away or unobserved")
    marker.update(lower=lower, observed=observed, candidates=candidates, links=[])
    if audit.get("warnings"):
        return
    for item, delta in marker["items"].items():
        hits = [
            r
            for r in evidence
            if r["item"] == item and lower < r["drop"] <= r["seen"] <= observed
        ]
        if len(hits) != 1 or hits[0]["count"] != delta:
            continue
        hit = hits[0]
        if all(
            any(
                s["focus"] == "foreground"
                and s["scene"] == hit["scene"]
                and s["a"] <= t < s["b"]
                for s in spans
            )
            for t in (hit["drop"], hit["seen"])
        ):
            marker["links"].append(hit)


def currency(folder, start, end, warnings, states, evidence, *, receipts=None, prices=None):
    history = list(csv_rows(wealth.ledger(folder)))
    if receipts is not None:
        # The recorder may still have a pre-reload display module in memory.
        # Read the original evidence directly without constructing a live wallet.
        for r in history:
            entry = inventory_value.receipt(r, receipts[-1][1] if receipts else None, wealth._counts)
            if entry is not None and entry[0] <= end:
                receipts.append(entry)
    rows = sorted(
        (r for r in history if start <= epoch(r["Timestamp"]) <= end
         and not wealth._scope_receipt(r).get("unchanged")),
        key=lambda r: epoch(r["Timestamp"]),
    )
    if not rows:
        return []
    wallets = [wealth._counts(r) for r in rows]
    try:
        fixed = fixed_prices(folder, rows, history, wallets, prices)
    except BAD_DATA:
        fixed = None
    if fixed is None:
        warnings.append(
            "Closing prices could not be fully reconstructed. Only recorded estimates are shown."
        )
    markers = []
    previous_read = None
    for i, r in enumerate(rows):
        prev, curr = wallets[i - 1], wallets[i]
        items = {
            k: curr.get(k, 0) - prev.get(k, 0)
            for k in sorted(curr.keys() | prev.keys())
            if i and curr.get(k, 0) != prev.get(k, 0)
        }
        value = float(r["TotalDiv"]) if r["TotalDiv"] else None
        if value is not None and not math.isfinite(value):
            raise ValueError("Invalid wallet value")
        markers.append(
            dict(
                t=epoch(r["Timestamp"]),
                event=r["Event"],
                scan=r["ScanID"],
                recorded=value,
                fixed=fixed[i] if fixed else None,
                items=items if i else None,
                partial=r["Held"] != r["Priced"],
            )
        )
        if r["Event"] == "Inventory":
            audit = json.loads(r.get("BalanceRead") or "{}")
            if audit.get("opening"):
                markers[-1]["opening"] = audit["opening"]
            before = {k: n for k, n in audit.get("before", {}).items() if n}
            if (
                previous_read is not None
                and items
                and before == prev
                and wallets[previous_read] == before
            ):
                locate(
                    markers[-1], audit, markers[previous_read]["t"], states, evidence
                )
            # A partial confirmation cannot set the lower time bound of a
            # later recovery for an entirely different, deferred holding.
            previous_read = None if audit.get("source") == "currency_partial" else i
        elif r["Event"] == "Edit" or items:
            previous_read = None
    return markers


def bag_movements(states):
    """Show what changed between two bag observations. Never infer income from a transfer."""
    previous = lower = None
    zones = set()
    interrupted = panel_open = False
    for s in states:
        if s.get("login"):
            previous = lower = None
            zones.clear()
        if s.get("entry"):
            interrupted = True
        interrupted |= s["focus"] != "foreground"
        zones.add((s["code"], s["scene"]))
        panel_open |= bool(s["panel"])
        if not s.get("bag"):
            continue
        bag = json.loads(s["bag"])
        counts = bag["counts"]
        if not isinstance(counts, dict) or any(
            isinstance(n, bool) or not isinstance(n, int) or n <= 0 for n in counts.values()
        ):
            raise ValueError("Invalid bag counts")
        panel = "Stash" if bag["stash"] else PANEL_NAMES.get(s["panel"], "Inventory")
        # Keep where we SAW it separate from what occurred between the two views.
        if previous is None:
            interval = "First view"
        elif interrupted:
            interval = "Interrupted"
        elif len(zones) > 1:
            interval = "Mixed areas"
        elif panel_open or bag["stash"]:
            interval = "Panel open"
        elif not s["code"] or not s["scene"]:
            interval = "Unknown area"
        else:
            interval = "Same area"
        for item in sorted(counts.keys() | (previous or {}).keys()):
            before = previous.get(item, 0) if previous is not None else None
            after = counts.get(item, 0)
            if before != after:
                yield dict(t=s["a"], lower=lower, panel=panel, scene=s["scene"] or s["code"] or "Unknown",
                           interval=interval, item=item, before=before, after=after,
                           delta=None if before is None else after-before)
        previous, lower = counts, s["a"]
        zones = {(s["code"], s["scene"])}
        interrupted = False
        panel_open = bool(s["panel"] or bag["stash"])


def link_bag_changes(markers, movements):
    """Annotate only an exact, unique movement in the existing reconciliation interval."""
    for m in markers:
        if "lower" not in m:
            continue
        for item, delta in m["items"].items():
            candidates = [b for b in movements if b["item"] == item and b["delta"] is not None
                          and m["lower"] < b["t"] < m["observed"]]
            if len(candidates) == 1 and candidates[0]["delta"] == delta and candidates[0]["panel"] == "Inventory":
                m.setdefault("bag_seen", []).append(candidates[0])


def earning_times(db, receipts, states, start, end, live, prices, *, between=None):
    """Partition each receipt into earlier observations and a residual at confirmation."""
    if between is None:
        between = {}
    moves = inventory_value.for_session(db, receipts, states, start, end, live, between=between)
    return partition_receipts(receipts, moves, start, end, prices, between=between)


def partition_receipts(receipts, movements, start, end, prices, *, between=None):
    """Use the same sightings in the live breakdown and the final review."""
    moves = inventory_value.performance(receipts, movements, between or {}, start=start, end=end)
    for m in moves:
        m["div"] = m["delta"] * prices[m["item"]] if m["item"] in prices else None
    return sorted(moves, key=lambda m: m["t"])


def area_performance(states, projected, *, settled):
    """Use the board's visit grouping and rate floors, without its display limit."""
    from monitor_data import area_rows

    rows = area_rows(states, (), projected, (), False, settled=settled, limit=None)
    return [dict(scene=r.label, code=r.area_code, focus=r.focus, elapsed=r.span, div=r.div,
                 focused_rate=r.rates()[1], elapsed_rate=r.rates(elapsed=True)[1],
                 inferred=r.div_estimated, partial=r.div_partial,
                 **({"provisional": True} if r.div_provisional else {})) for r in rows]


def area_projection(states, projected, *, settled, estimates=()):
    """Keep the old location input stable for checksum-bound reviews."""
    locations, reconstructed = {}, {}
    for i, m in enumerate(projected):
        if m.get("allocation"):
            reconstructed[str(i)] = {k: m[k] for k in ("scene", "basis", "observed_at", "allocation")}
        elif m.get("exchange_observation"):
            continue  # additive evidence below leaves v1 enrichment identities intact
        elif m.get("inferred") or m.get("non_field"):
            locations[str(i)] = {k: m[k] for k in ("scene", "basis", "observed_at", "non_field") if k in m}
    offsets = {str(i): m["area_offset"] for i, m in enumerate(projected) if m.get("area_offset")}
    return dict(locations=locations, area_reconstruction=reconstructed,
                **({"area_offsets": offsets} if offsets else {}),
                area_rates=area_performance(states, [*projected, *estimates], settled=settled),
                **({"area_estimates": estimates} if estimates else {}))


def _recover_locations(data, path, envelope, projected):
    """Restore only lost corroboration bound by the original enrichment.

    The diagnostic ring overwrites old crops. Never trust an older page's
    template, rates, amounts, or other model fields. The caller still
    validates the entire packet and recomputes the historical statement.
    """
    from history_enrichment import identity

    if identity(data) == envelope["original"]:
        return data
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 32 * 1024 * 1024:
        return data
    marker = b'<script id="data" type="application/json">'
    payload = path.read_bytes().partition(marker)[2].partition(b"</script>")[0]
    try:
        saved = json.loads(payload)["locations"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return data
    current = data["locations"]
    if (not isinstance(saved, dict) or not current.keys() < saved.keys()
            or any(saved[k] != v for k, v in current.items())
            or identity(dict(data, locations=saved)) != envelope["original"]):
        return data
    rows = list(projected)
    for key in saved.keys() - current.keys():
        loc = saved[key]
        at = loc.get("observed_at")
        if (set(loc) != {"observed_at", "scene", "basis"} or at is None or not loc.get("basis")
                or not key.isdecimal() or int(key) >= len(rows)):
            return data
        i = int(key)
        s = next((s for s in data["states"] if s["a"] <= at < s["b"]), None)
        if (not s or not s["code"] or s["scene"] != loc["scene"] or rows[i].get("area")
                or rows[i].get("allocation") or rows[i]["delta"] <= 0):
            return data
        rows[i] = dict(rows[i], area=s["code"], inferred=True, **loc)
    return dict(data, **area_projection(data["states"], rows, settled=True, estimates=data.get("area_estimates", ())),
                archived_locations=sorted(saved.keys() - current.keys()))



def trade_sources(folder):
    """Read one journal publication plus the independently resolved player facts.

    This is report-only. No wallet, order or opportunity state is inferred from
    a declaration. A missing journal cannot make a player's report disappear.
    """
    from execution_shadow import folder as journal_folder
    from execution_performance import trading_summary

    folder = Path(folder)
    issues = []
    opportunities, declarations = [], {}
    try:
        path = journal_folder(folder) / "cohort.json"
        if path.is_file():
            cohort = json.loads(path.read_bytes())
            published = cohort.get("user_completions", {})
            if isinstance(published, dict):
                declarations = {aid: c for aid, c in published.items()
                                if aid and isinstance(c, dict) and c.get("attempt_id") == aid}
            if cohort.get("report_read_issues"):
                issues.append("The journal could not verify every player report.")
            rows = cohort.get("opportunities", [])
            if not isinstance(rows, list):
                raise ValueError("Invalid journal")
            opportunities = [r for r in rows if isinstance(r, dict)]
            if len(opportunities) != len(rows):
                issues.append("An unreadable trading record was skipped.")
    except BAD_DATA:
        issues.append("Trading journal unavailable. Measured results may be incomplete.")

    # Only use a cached declaration for its own attempt. A current, explicit
    # correction takes precedence, including an empty set after Undo.
    sessions = {}
    outcomes = {}
    conflicts = set()
    for row in opportunities:
        aid, cached, entry = row.get("attempt_id"), row.get("user_completion"), row.get("earnings")
        if not isinstance(aid, str) or not aid:
            continue
        if isinstance(entry, dict) and entry.get("session"):
            if sessions.setdefault(aid, entry["session"]) != entry["session"]:
                sessions[aid] = None
            prior = outcomes.setdefault(aid, row)
            if (prior["earnings"] != entry or prior.get("scan") != row.get("scan")
                    or row.get("earnings_withheld")):
                conflicts.add(aid)
        if isinstance(cached, dict) and cached.get("attempt_id") == aid:
            declarations.setdefault(aid, cached)
    try:
        import execution_assertions
    except ImportError as exc:
        if not isinstance(exc, ModuleNotFoundError) or exc.name != "execution_assertions":
            issues.append("Player reports unavailable. Check the execution reader.")
    else:
        try:
            if hasattr(execution_assertions, "Snapshot"):
                # Let the owner arbitrate corrections and truncated input streams.
                snapshot = execution_assertions.Snapshot(folder)
                snapshot.refresh(declarations)
                states = snapshot.states.values()
                if snapshot.errors:
                    issues.append("Some player reports are incomplete. Earlier evidence retained.")
            else:
                states = (state for _, state in execution_assertions.history(folder))
            for state in states:
                if isinstance(state, dict) and isinstance(state.get("attempt_id"), str) and state["attempt_id"]:
                    aid = state["attempt_id"]
                    cached = declarations.get(aid, {})
                    declarations[aid] = dict(state, gameplay=state.get("gameplay") or cached.get("gameplay"))
        except BAD_DATA + (sqlite3.Error, IndexError, ImportError):
            issues.append("Player reports incomplete. Cached confirmations may be out of date.")

    linked = {}
    for aid, state in declarations.items():
        sid = state.get("gameplay") or sessions.get(aid)
        if not isinstance(sid, str) or not sid:
            continue  # Never match on scan number, quote terms or wall time.
        steps, facts = state.get("steps") or [], state.get("facts") or []
        if not isinstance(steps, list) or not isinstance(facts, list):
            issues.append("Player report details incomplete.")
            steps = steps if isinstance(steps, list) else []
            facts = facts if isinstance(facts, list) else []
        if not (state.get("complete") is True or steps or facts):
            continue
        # Preserve structured facts with qualifiers and provenance. Do not
        # embed original conversations, quoted plans or inactive statements.
        keys = ("attempt_id", "scan_id", "source", "via", "at", "id", "revision", "completion_ids")
        report = {k: state[k] for k in keys if k in state}
        report["complete"] = state.get("complete") is True
        report["steps"] = [{k: step[k] for k in ("id", "at", "source", "step") if k in step}
                           for step in steps if isinstance(step, dict)]
        fields = ("field", "value", "unit", "qualifier", "step", "id", "at", "source", "reference", "report_id")
        report["facts"] = [{k: fact[k] for k in fields if k in fact}
                           for fact in facts if isinstance(fact, dict)]
        linked.setdefault(sid, []).append(report)

    measured = {}
    for aid, row in outcomes.items():
        entry = row["earnings"]
        value = entry.get("marked_div")
        if (aid in conflicts or "scan" not in row
                or not isinstance(entry["session"], str)
                or entry.get("basis") not in ("settled", "corroborated")
                or "marked_div" not in entry
                or (value is not None and (type(value) not in (float, int) or not math.isfinite(value)))
                or type(entry.get("net_gold")) is not int or not isinstance(entry.get("net"), dict)
                or not all(type(n) is int for n in entry["net"].values())):
            issues.append("Conflicting trading evidence. A financial result was withheld.")
            continue
        measured.setdefault(entry["session"], []).append(dict(
            scan=row["scan"], attempt_id=aid, session=entry["session"], basis=entry["basis"],
            marked_div=value, net=entry["net"], net_gold=entry["net_gold"]))
    results = {}
    for sid in measured.keys() | linked.keys():
        rows, statements = measured.get(sid, []), linked.get(sid, [])
        result = dict(rows=rows, **trading_summary(rows))
        if statements:
            result.update(confirmations=statements,
                          confirmed_count=sum(r["complete"] for r in statements))
        results[sid] = result
    return results, issues


def trading_results(folder, session_id):
    """One measured outcome per attempt. Completion is a separate fact."""
    return trade_sources(folder)[0].get(session_id)


def review(db, folder, session_id=None, *, enriched=True, checkpoint=None):
    cur = db.cursor()
    cur.row_factory = sqlite3.Row
    if not cur.execute(
        "SELECT 1 FROM sqlite_master WHERE name='gold_sessions'"
    ).fetchone():
        return None
    trading, trade_issues = trade_sources(folder)
    if session_id is None:
        session_id = session_eligibility.latest(session_eligibility.assess(db, folder, trades=trading))
    s = cur.execute("SELECT * FROM gold_sessions WHERE id=?", (session_id,)).fetchone()
    if not s:
        return None
    if not re.fullmatch(r"[\w-]+", s["id"]):
        raise ValueError("Invalid session ID")
    start, end = s["start"], s["seen"]
    state_rows = cur.execute(
        "SELECT * FROM gold_states WHERE session=? ORDER BY start", (s["id"],)
    )
    state_rows = list(map(dict, state_rows))
    if checkpoint:
        checkpoint()
    states = observed_states(state_rows, start, end)
    rows = cur.execute(
        "SELECT * FROM gold_events WHERE session=? ORDER BY observed_utc, seq",
        (s["id"],),
    ).fetchall()
    changes = list(differences(rows, states))
    warnings = []
    try:
        evidence = sightings(folder / "live" / "reviews" / (s["id"] + ".evidence.json"))
    except BAD_DATA:
        evidence = []
        warnings.append("Invalid recording annotations. No sightings linked.")
    earnings = []
    between = {}
    timing_available = False
    receipts, prices = [], {}
    try:
        markers = currency(folder, start, end, warnings, states, evidence,
                           receipts=receipts, prices=prices)
    except BAD_DATA:
        markers = []
        warnings.append(
            "Currency history incomplete. Rebuild after the wallet writer finishes."
        )
    else:
        try:
            earnings = earning_times(db, receipts, states, start, end, s["ended"] is None,
                                     prices, between=between)
            timing_available = True
        except BAD_DATA:
            warnings.append("Inventory timing unavailable. Confirmed wallet entries are unchanged.")
    # Preserve the original economic timeline. Only the Timing display and
    # its archived rendering need the separate location evidence.
    projection = dict(locations={}, area_rates=[], area_reconstruction={})
    projected = []
    report_evidence = {}
    if checkpoint:
        checkpoint()
    if timing_available and (earnings or receipts):
        try:
            _, anchors = inventory_value.anchors(db, receipts, start, end, states)
            projected, estimates = area_evidence.display(
                folder, session_id, start, states, earnings, anchors, prices,
                review_rows=state_rows if s["ended"] is not None else None,
                report_evidence=report_evidence if s["ended"] is not None else None,
            )
            if projected or estimates:
                projection = area_projection(states, projected, settled=s["ended"] is not None, estimates=estimates)
        except BAD_DATA:
            warnings.append("Area estimates unavailable. Confirmed wallet entries are unchanged.")
    if len(evidence) != sum(len(m.get("links", [])) for m in markers):
        warnings.append(
            "Some recording sightings had no unique match. No quantities were added."
        )
    try:
        movements = list(bag_movements(states))
        link_bag_changes(markers, movements)
    except BAD_DATA:
        movements = []
        warnings.append("Bag observations incomplete. Wallet totals are unaffected.")
    checks = []
    if cur.execute(
        "SELECT 1 FROM sqlite_master WHERE name='currency_checks'"
    ).fetchone():
        checks = [
            dict(t=t, event="Currency check")
            for (v,) in cur.execute(
                "SELECT confirmed_utc FROM currency_checks WHERE confirmed_utc BETWEEN ? AND ?",
                (iso(start), iso(end)),
            )
            if start <= (t := epoch(v)) <= end
        ]
    try:
        match_trades(
            changes, csv_rows(folder / "live" / "executed_trades.csv"), s["id"]
        )
    except BAD_DATA:
        warnings.append(
            "Trade history incomplete. Check the trade log before attributing fees."
        )
    if checkpoint:
        checkpoint()
    vendor_runs(changes)
    marks = sorted(markers + checks, key=lambda m: m["t"])
    visits = list(stretches(states, changes, marks))
    opening = rows[0]["balance"] - (rows[0]["net"] or 0) if rows else None
    closing = rows[-1]["balance"] if rows else None
    if rows and (
        opening + sum(c["net"] for c in changes) != closing
        or any(r["net"] is None for r in rows[1:])
    ):
        warnings.append(
            "Wallet readings have a break. Measured changes may exclude missing gold movements."
        )
    try:
        history = historical_analysis.project(
            folder / "live" / "reviews" / (s["id"] + ".history.json"),
            s, state_rows, states, rows, changes,
        )
    except BAD_DATA:
        history = None
        warnings.append("Check historical evidence or wallet continuity. Statement withheld.")
    eligibility = session_eligibility.assess(
        db, folder, only={session_id}, detailed=True, trades=trading)[session_id]
    data = dict(
        id=s["id"],
        eligibility=eligibility,
        history=history,
        start=start,
        end=end,
        ended=s["ended"] is not None,
        states=states,
        visits=visits,
        changes=changes,
        currency=markers,
        earnings=earnings,
        **projection,
        timing_available=timing_available,
        between_sessions=[dict(t=t, items=items) for t, items in between.items()],
        bag=movements,
        checks=checks,
        warnings=warnings,
        opening=opening,
        closing=closing,
        readings=[[epoch(r["observed_utc"]), r["balance"]] for r in rows],
        gold_coverage=gold_coverage.describe(start, end, rows, states, changes),
    )
    if s["ended"] is not None:
        try:
            edges = gold_coverage.observation_edges(session_id, start, end, state_rows, rows)
            if edges:
                data["gold_coverage"]["sightings"] = edges
        except BAD_DATA:
            warnings.append("Observation times unavailable. Recorded gold balances are unchanged.")
        try:
            tentative = gold_coverage.tentative(session_id, start, end, state_rows)
            if tentative:
                data["gold_coverage"]["tentative"] = tentative
        except BAD_DATA:
            warnings.append("Tentative gold samples unavailable. Recorded balances are unchanged.")
    if enriched and data["ended"] and eligibility["included"]:
        root = folder / "live" / "reviews"
        path = root / (s["id"] + ".enrichment.json")
        if path.exists():
            from history_enrichment import apply

            def project(notes):
                return historical_analysis.project(
                    root / (s["id"] + ".history.json"), s, state_rows, states,
                    rows, changes, supplement=notes,
                )

            try:
                envelope = json.loads(path.read_text("utf-8"))
                restored = _recover_locations(data, root / (s["id"] + ".html"), envelope, projected)
                data = apply(envelope, restored, project)
            except BAD_DATA:
                warnings.append("Historical evidence is stale or invalid. Showing the original review.")
    # Keep v1 enrichment identities and the original signed statement intact.
    # The association must see the final splits, reversals and reviewed items.
    cash = (data["history"] or {}).get("cash")
    if cash:
        links = gold_returns.links(states, changes, rows=rows, cash=cash)
        if links:
            data["gold_returns"] = {str(k): v for k, v in links.items()}
    if checkpoint:
        checkpoint()
    if projected or changes:
        import session_economy

        try:
            detail = session_economy.project(folder, data, projected)
            if detail:
                data["economy"] = detail
        except BAD_DATA:
            warnings.append("Economic intervals unavailable. Original statement retained.")
        if (projected and report_evidence and not data.get("enrichment")
                and not data.get("archived_locations")):
            from report_origin import reconcile

            try:
                detail = data.get("economy", {})
                links, adjusted = reconcile(data, projected, detail, **report_evidence)
                if links:
                    rates = area_performance(states, [*adjusted, *data.get("area_estimates", ())], settled=True)
                    data["economy"] = dict(detail, origins=links, area_rates=rates)
            except BAD_DATA:
                warnings.append("Additional economic origins unavailable. Original area totals retained.")
    warnings.extend(dict.fromkeys(trade_issues))
    if s["id"] in trading:
        data["trading"] = trading[s["id"]]
    return data


def render(data, template):
    content = json.dumps(data, allow_nan=False, separators=(",", ":")).replace(
        "<", r"\u003c"
    )
    return template.replace("__REVIEW_DATA__", content).encode("utf-8")


def write_review(db, folder, session_id=None, *, save=None, index=True, checkpoint=None):
    data = review(db, folder, session_id, checkpoint=checkpoint)
    if not data:
        return None
    if checkpoint:
        checkpoint()
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    path = folder / "live" / "reviews" / (data["id"] + ".html")
    (save or atomic)(path, render(data, template))
    if index and data["ended"]:
        session_performance.publish(db, folder, save=save, checkpoint=checkpoint)
    return path
