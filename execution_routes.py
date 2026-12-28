"""Durable route choice, evidence association and outstanding personal orders.

No GUI, official ledger, input or split-order support. The original forecast
and the observations remain immutable. A decision is never a posting.
"""
from collections import Counter
from datetime import datetime, timedelta
import json

from execution_evidence import elapsed, key, utc

CLOSE = {"pass": "passed", "skip": "passed", "abandon": "abandoned"}
CHOICES = {"select", "resume", *CLOSE}
FIELDS = ("give", "take", "offered", "requested")
# Only limits inference from an isolated alert / most recent interaction.
# It never expires a decision, the observations, or a pending personal order.
IMPLICIT_LINK_SECONDS = 5 * 60


def decisions(alert, rows):
    start = utc(alert["timestamp"])
    for r in sorted(
        (r for r in rows if r["kind"] == "decision" and r["source"] == "desk"),
        key=lambda r: (r["at"], r["id"]),
    ):
        f = r["facts"]
        if (
            r["at"] >= start
            and f.get("decision") in CHOICES
            and f.get("session", alert["session"]) == alert["session"]
            and f.get("scan_id", alert["scan_id"]) == alert["scan_id"]
            and utc(f.get("alert", start)) == start
        ):
            yield r


def import_decisions(j, aid, plans, alert, through):
    """Accept existing desk skips and immutable decisions for this exact alert."""
    stem = f'{alert["session"]}-{alert["scan_id"]}'
    legacy = plans / f"{stem}.decision.json"
    changed = False
    for path in [legacy, *sorted((plans / f"{stem}.intent").glob("*.json"))]:
        if not path.is_file():
            continue
        d = json.loads(path.read_bytes())
        if (
            not isinstance(d, dict)
            or d.get("alert") != alert["timestamp"]
            or d.get("scan_id") != alert["scan_id"]
            or d.get("session", alert["session"]) != alert["session"]
            or d.get("decision") not in CHOICES
        ):
            raise ValueError("Decision does not identify this forecast")
        if path != legacy and (
            d.get("session") != alert["session"] or d.get("id") != path.stem or d.get("version") != 1
        ):
            raise ValueError("Invalid immutable decision")
        at = utc(d["at"])
        if at < utc(alert["timestamp"]):
            raise ValueError("Decision predates forecast")
        if at > through:
            continue
        before = j.db.total_changes
        ref = key(aid, d["at"]) if path == legacy else key(aid, "choice", d["id"])
        j.observe(aid, "decision", at, "desk", ref, d)
        changed |= j.db.total_changes > before
    return changed


def stop_at(alert, rows):
    return next((r["at"] for r in decisions(alert, rows) if r["facts"]["decision"] in CLOSE), None)


def _covered_visit(rows, anchor, end, session):
    """Continuous affirmative foreground coverage, never inferred from silence."""
    through = anchor
    for r in sorted((r for r in rows if r["kind"] == "context"), key=lambda r: r["facts"]["start"]):
        f = r["facts"]
        if f["stop"] <= anchor or f["start"] >= end:
            continue
        if (
            f["session"] != session
            or f.get("panel") != "exchange"
            or f.get("focus") != "foreground"
            or elapsed(through, f["start"]) > 0.001
        ):
            return False
        through = max(through, f["stop"])
    return through >= end


def _continuation(report, debit, previous, actual):
    """Re-anchor a next leg after a visibility break, never infer a withdrawal.

    Require independent evidence on *both* sides of the break. A positive
    stack supports continuity of terms, not its origin or a balance delta.
    """
    from gold_activities import activity

    alert = report["forecast"]
    session = (alert.get("gold_read") or {}).get("session")
    start, at = previous["first_terminal"], debit["at"]
    f = debit["facts"]
    since = utc(f["previous_utc"])
    if (
        not start
        or previous["state"] != "completed"
        or not start < since < at
        or elapsed(start, at) > IMPLICIT_LINK_SECONDS
        or not session
        or f.get("segment") != session
        or f.get("context") != "hideout"
        or f.get("visibility") != "visible"
        or f.get("crossed_areas") != []
        or elapsed(since, at) > 5
        or debit["source"] != "wallet"
        or actual["leg"] != previous["leg"] + 1
        or previous["take"] != actual["give"]
        or previous["requested"] != actual["offered"]
        or any(
            actual[k] != alert["best_loop"]["orders"][actual["leg"] - 1][k] for k in (*FIELDS, "fee")
        )
        or actual["fee"] != -f["net"]
        or not previous["_cards"]
        or previous["_cards"][0]["facts"].get("session") != session
    ):
        return None

    staged = next(
        (
            p["proof"][1]
            for p in previous["pickups"]
            if p["role"] == "received" and p["quantity"] == actual["offered"] and p["at"] <= since
        ),
        None,
    )
    stop = utc((datetime.fromisoformat(at) + timedelta(seconds=3)).isoformat())
    relevant = [r for r in report["evidence"] if start <= r["at"] <= stop]
    for r in relevant:
        when, kind, facts = r["at"], r["kind"], r["facts"]
        if kind == "gap" and facts.get("reason") == "expired":
            return None
        if (
            kind == "gold"
            and r["id"] != debit["id"]
            and facts.get("net")
            and (when <= at or facts.get("net") == f["net"])
        ):
            return None
        if (
            kind == "context"
            and when <= at
            and (
                facts.get("session") != session
                or facts.get("panel") not in (None, "exchange", "stash")
                or (facts.get("area") and activity(facts["area"]) != "hideout")
            )
        ):
            return None
        if kind == "ledger" and facts["row"]["Event"] in ("Scan", "Edit") and when <= at:
            return None
        if (
            kind == "editor"
            and facts.get("ready")
            and facts.get("state") == "stable"
            and 0 <= elapsed(when, since) <= 3
            and any(facts.get("observed", {}).get(k) != actual[k] for k in (*FIELDS, "fee"))
        ):
            return None
        if (
            kind == "inventory_point"
            and r["source"] == "bag_cells"
            and facts.get("session") == session
            and facts["available"] <= since
            and facts.get("host_panel") == "exchange"
            and facts.get("focus") == "foreground"
            and activity(facts.get("host_area") or "") == "hideout"
            and not any(facts["point"].get(k) for k in ("cursor_filtered", "gap", "context_gap"))
            and any(
                i.get("item") == actual["give"] and i.get("quantity") == actual["offered"]
                for i in facts["point"].get("items", ())
            )
        ):
            staged = r["id"]
    if staged:
        return _fresh_appearance(relevant, previous, actual, session, staged)
    return None


def _fresh_appearance(rows, previous, actual, session, staged):
    """One empty-to-occupied transition. Repeated readings witness one post."""
    from execution_support import _readable

    since, at = actual["charge_bounds"]
    empty, cards, cleared = None, [], False
    prior_ids = {c["id"] for c in previous["_trail"]}
    for r in sorted(rows, key=lambda row: row["at"]):
        when, kind, facts = r["at"], r["kind"], r["facts"]
        if r["source"] != "order_cards" or kind not in ("panel", "card"):
            continue
        if facts.get("session") != session:
            return None
        if kind == "panel":
            if (
                facts.get("visible_count") == 0
                and facts.get("empty_counter") is True
                and facts.get("cards") == []
            ):
                if not cards and when < at:
                    empty = r
                elif cards:
                    cleared = True
                else:
                    return None
            elif facts.get("visible_count") != 1 or len(facts.get("cards", [])) != 1:
                return None
            continue
        if r["id"] in prior_ids and not empty:
            continue
        # A withdrawal tooltip can hide the last frame after identity was
        # established. Never use it as an anchor or ignore a conflict.
        if (
            len(cards) >= 2
            and not cleared
            and facts.get("occluded")
            and _readable(facts)
            and all(facts[k] == actual[k] for k in FIELDS)
            and facts.get("slot") == cards[-1]["facts"]["slot"]
            and facts.get("label") == cards[-1]["facts"]["label"]
        ):
            continue
        if (
            not empty
            or cleared
            or not _readable(facts)
            or facts.get("occluded")
            or any(facts.get(k) != actual[k] for k in FIELDS)
            or facts.get("slot") is None
            or facts.get("label") not in ("listed", "completed")
            or when <= since
            or (not cards and not 0 < elapsed(empty["at"], when) <= 3)
        ):
            return None
        cards.append(r)
    if (
        len(cards) < 2
        or len({r["facts"]["slot"] for r in cards}) != 1
        or cards[0]["id"] != actual["posting_proofs"][1]
    ):
        return None
    return dict(empty=empty["id"], staged=staged, cards=[r["id"] for r in cards[:2]])


def association(report, debit, previous=None, actual=None):
    """Return a review reason when intent cannot safely bridge an evidence gap.

    Only short-lived inference from the alert or a fresh decision is allowed.
    A delayed selected route can use fresh, exact pre-charge editor evidence.
    After another scan or session require renewed attribution for an initial
    post. Existing order *observations* do not go through this gate.
    """
    alert = report["forecast"]
    rows = report["evidence"]
    at = debit["at"]
    start = utc(alert["timestamp"])
    choices = list(decisions(alert, rows))
    if any(r["at"] <= at and r["facts"]["decision"] in CLOSE for r in choices):
        return "posting after route closed"
    if previous is not None:
        start = max(
            [previous["first_terminal"] or previous["charge_bounds"][1]]
            + [p["at"] for p in previous["pickups"] if p["at"] <= at]
        )
    adopted = [r for r in choices if r["at"] <= at and r["facts"]["decision"] in ("select", "resume")]
    last = adopted[-1]["at"] if adopted else None
    if last and last > utc(debit["facts"]["previous_utc"]):
        return "selection overlaps posting"
    anchor = max(start, last or start)
    intervening = [r for r in rows if anchor < r["at"] < at]
    switched = any(
        r["kind"] == "ledger" and r["facts"].get("row", {}).get("Event") in ("Scan", "Edit")
        for r in intervening
    )
    session = debit["facts"].get("segment")
    changed_session = (alert.get("gold_read") or {}).get("session") not in (None, session)
    if switched or (previous is None and changed_session and not last):
        return "new sizing or recorder before posting"
    if previous and previous["leg"] == actual["leg"] and previous["state"] != "cancelled":
        if not any(p["role"] == "returned" and p["at"] < at for p in previous["pickups"]):
            return "relist without a witnessed return"
    interrupted = any(
        (r["kind"] == "gap" and r["facts"].get("reason") in ("away", "focus_lost"))
        or (
            r["kind"] == "gold" and r["facts"].get("net") and (previous is None or r["facts"]["net"] < 0)
        )
        or (r["kind"] == "context" and r["facts"].get("panel") not in (None, "exchange"))
        for r in intervening
    )
    if (
        not interrupted
        and not (previous is None and changed_session)
        and elapsed(anchor, at) <= IMPLICIT_LINK_SECONDS
    ):
        return None
    if adopted or previous:
        if not interrupted and _covered_visit(
            rows, anchor, utc(debit["facts"]["previous_utc"]), session
        ):
            return None
        target = actual or alert["best_loop"]["orders"][0]
        for r in intervening:
            f = r["facts"]
            if (
                r["kind"] == "editor"
                and r["source"] == "editor_feed"
                and f.get("session") == session
                and f.get("ready")
                and f.get("state") == "stable"
                and not f.get("gap")
                and 0 <= elapsed(r["at"], utc(debit["facts"]["previous_utc"])) <= 3
                and all(f.get("observed", {}).get(k) == target[k] for k in (*FIELDS, "fee"))
                and target["fee"] == -debit["facts"]["net"]
            ):
                return None
    if previous and (proof := _continuation(report, debit, previous, actual)):
        actual["continuation"] = proof
        return None
    return "unconfirmed continuity before posting"


def _sightings(alert, rows, until):
    """Literal card evidence, including confused variants. Never count as fills."""
    legs = alert["best_loop"]["orders"]
    groups = {}
    for r in rows:
        if r["kind"] != "card" or r["source"] != "order_cards":
            continue
        f = r["facts"]
        if f.get("label") not in ("listed", "cancelled", "completed"):
            continue
        terms = tuple(f.get(k) for k in FIELDS)
        hits = [i for i, p in enumerate(legs, 1) if all(p[k] == f.get(k) for k in FIELDS)]
        if not hits:
            # A name mismatch stays a mismatch even if both counts fit.
            if not any(sum(p[k] == f.get(k) for k in FIELDS) >= 3 for p in legs):
                continue
        if until and r["at"] >= until and terms not in groups:
            continue
        group = groups.setdefault(
            terms,
            dict(
                terms=dict(zip(FIELDS, terms)),
                possible_legs=hits,
                first=r["at"],
                first_proof=r["id"],
                states=[],
                attributed=False,
            ),
        )
        group.update(last=r["at"], last_proof=r["id"])
        group["samples"] = group.get("samples", 0) + 1
        if f.get("ambiguous") or f.get("occluded") or None in terms or not hits:
            group["requires_identity_review"] = True
        state = (f["label"], f.get("buy_badge"), f.get("sell_badge"))
        if not group["states"] or tuple(group["states"][-1]["display"]) != state:
            group["states"].append(dict(at=r["at"], proof=r["id"], display=list(state)))
    return list(groups.values())


def attach(view, report, rows):
    alert = report["forecast"]
    actions = list(decisions(alert, rows))
    closed = next((r for r in actions if r["facts"]["decision"] in CLOSE), None)
    choice = next((r for r in actions if r["facts"]["decision"] in ("select", "resume")), None)
    orders = view["orders"]
    last = closed and closed["at"]
    sightings = []
    if not orders or view.get("unlinked_debits") or orders[-1]["leg"] < len(alert["best_loop"]["orders"]):
        linked = {tuple(o[k] for k in FIELDS) for o in orders}
        for group in _sightings(alert, rows, last):
            if tuple(group["terms"][k] for k in FIELDS) in linked:
                continue
            if not orders or (
                group["first"] > orders[-1]["charge_bounds"][1]
                and any(n > orders[-1]["leg"] for n in group["possible_legs"])
            ):
                sightings.append(group)
    disposition = CLOSE[closed["facts"]["decision"]] if closed else "selected" if choice else "offered"
    if view["status"] in ("reconciled", "route_observed"):
        disposition = "completed"
    aid = view["attempt_id"]
    plan_id = key("single-plan/v1", aid, alert["best_loop"]["orders"])
    legs = []
    for n, p in enumerate(alert["best_loop"]["orders"], 1):
        leg_id = key(plan_id, "leg", n - 1)
        legs.append(dict(leg_id=leg_id, post_id=key(leg_id, n - 1), terms=p))
    open_ids = []
    for o in orders:
        leg = legs[o["leg"] - 1]
        o["leg_id"] = leg["leg_id"]
        o["planned_post_id"] = leg["post_id"]
        o["progress"] = (
            "collected"
            if o.get("last_pickup") and "spent" in o
            else (
                "awaiting_collection"
                if o.get("first_terminal")
                else "partial"
                if o["partials"]
                else "listed"
            )
        )
        if o["progress"] != "collected":
            open_ids.append(o["order_id"])
        o["withdrawn"] = dict(sum_pickups(o["pickups"]))
        if o.get("first_terminal"):
            o["uncollected"] = {
                role: max(0, n - o["withdrawn"].get(role, 0))
                for role, badge in (("returned", "sell_badge"), ("received", "buy_badge"))
                if (n := o.get("first_display", {}).get(badge)) is not None
            }
    if not orders and view["status"] == "awaiting_post":
        if sightings or view.get("unlinked_debits"):
            view.update(status="review")
            view["issues"].append("card or posting evidence without a verified order link")
        elif closed:
            view["status"] = "skipped" if disposition == "passed" else "abandoned"
        elif choice:
            view["status"] = "selected"
    view["route"] = dict(
        plan_id=plan_id,
        legs=legs,
        disposition=disposition,
        explicit_close=CLOSE[closed["facts"]["decision"]] if closed else None,
        open=disposition in ("selected", "offered"),
        selection=choice and choice["id"],
        closed_at=last,
        decisions=[r["id"] for r in actions],
        outstanding=open_ids,
        watch=bool(open_ids or view["status"] == "review" or disposition in ("selected", "offered")),
    )
    if sightings:
        view["unassigned_cards"] = sightings


def partition_sightings(view, alert, rows, end):
    """Don't merge a later trade into an earlier, bounded implicit comparison.

    Keep later candidates separately. Never stop observing, close an explicit
    choice or limit the matching of pending orders to this review interval.
    """
    route = view["route"]
    if route["selection"] or route["outstanding"] or route["closed_at"]:
        return
    groups = view.get("unassigned_cards", ())
    if not any(g["last"] > end for g in groups):
        return
    terms = {tuple(g["terms"][k] for k in FIELDS) for g in groups}

    def candidates(later):
        subset = (r for r in rows if (r["at"] > end) == later)
        return [g for g in _sightings(alert, subset, None)
                if tuple(g["terms"][k] for k in FIELDS) in terms]

    view.update(unassigned_cards=candidates(False), later_sightings=candidates(True))


def sum_pickups(pickups):
    counts = Counter()
    for p in pickups:
        counts[p["role"]] += p["quantity"]
    return counts
