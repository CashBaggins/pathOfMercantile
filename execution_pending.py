"""Positive evidence of an order observation awaiting a private receipt.

A queue or heartbeat cannot prove a fill, nor can a newer heartbeat, a
different session or an empty queue withdraw an earlier positive witness.
"""
from execution_evidence import utc
import order_notice as notice


def _mapping(x):
    return x if isinstance(x, dict) else {}


def witnesses(buffer, observer, recorder):
    """Prefer exact frame keys. Support older time-only merchant diagnostics."""
    items = set()

    def add(session, at, digest=""):
        if not isinstance(session, str) or not session or not isinstance(digest, str):
            return
        try:
            items.add((session, utc(at), digest))
        except (ValueError, TypeError, OverflowError):
            pass

    for entry in notice.outstanding(buffer):
        add(*entry)
    observer = _mapping(observer)
    sid = observer.get("session")
    if not sid or (recorder and recorder != sid):
        return items
    pressure = _mapping(observer.get("pressure"))
    stop = _mapping(pressure.get("shutdown"))
    queue = _mapping(observer.get("persistence"))
    final = _mapping(stop.get("persistence"))
    for group in (queue, final):
        add(sid, group.get("oldest"))
    add(sid, pressure.get("oldest_queued"))
    for group in (pressure, stop):
        add(sid, _mapping(group.get("in_flight")).get("at"))
    if any((
        queue.get("volatile"), queue.get("pending"), observer.get("queued"),
        pressure.get("unsaved"), stop.get("unsaved"), final.get("pending"),
    )):
        add(sid, observer.get("last_sample"))
    return items


def in_window(panels, view, end):
    return {p for p in panels if view["alert_utc"] <= p[1] <= end}


def linked_sessions(view, alert, cache):
    """A visit to the exchange isn't an order link. Follow the accepted proof IDs."""
    ids = set((view.get("support") or {}).get("claims", ()))
    sessions = set()
    if origin := _mapping(alert.get("gold_read")).get("session"):
        sessions.add(origin)
    for order in view.get("orders", ()):
        ids.update(order.get("posting_proofs", ()))
        ids.update((order.get("continuation") or {}).get("cards", ()))
        for pickup in order.get("pickups", ()):
            ids.update(pickup["proof"])
    for movement in (view.get("collection") or {}).get("withdrawals", ()):
        if sid := movement.get("session"):
            sessions.add(sid)
    for key in ("review_window", "review_fragments", "observed_sequence"):
        if sid := ((view.get(key) or {}).get("progress") or {}).get("session"):
            sessions.add(sid)
    if ids and cache:
        for row in cache[2]:
            if row["id"] in ids:
                f = row["facts"]
                if sid := f.get("session") or f.get("segment"):
                    sessions.add(sid)
    return sessions


def check(panels, prior, view, end, sessions, cache):
    """Resolve only against evidence actually linked to this consumer.

    A witnessed admission is saved with the private projection. A blank health
    file, idle writer or a later commit number never answers that admission.
    Keep only unresolved keys and one example per kind of terminal loss.
    """
    previous = prior.get("order_receipts", {})
    possible = in_window(panels, view, end)
    accepted = {tuple(p) for p in previous.get("unconfirmed", ())}
    possible.update(accepted)
    possible.update(tuple(p) for p in previous.get("candidates", ()))
    # Do not create a second claim from the coarser heartbeat, or
    # accidentally let that witness replace an exact identity.
    for sid, at, digest in tuple(possible):
        if digest:
            possible.discard((sid, at, ""))
    losses = previous.get("gaps", {}).copy()
    if possible and cache:
        readings = cache[2]
        # Resolve exact identities before considering any later break. A late
        # recovery may have imported a panel and the restart in one batch.
        breaks = []
        for row in readings:
            if row["kind"] == "panel":
                sid = row["facts"]["session"]
                possible.discard((sid, row["at"], ""))
                possible.discard((sid, row["at"], row["ref"].rsplit("/", 1)[-1]))
            elif row["kind"] == "gap" and row["source"] == "exchange_spool":
                reason = row["facts"].get("reason")
                if reason in ("recognition_failed", "observer_start", "observer_stop", "expired"):
                    breaks.append((reason, row))
        for sid, at, digest in sorted(possible):
            for reason, gap in breaks:
                owner = gap["ref"].rsplit("/", 1)[0]
                if reason == "recognition_failed":
                    actual = _mapping(gap["facts"].get("source")).get("digest")
                    if owner != sid or gap["at"] != at or (digest and actual != digest):
                        continue
                elif gap["at"] <= at or (reason == "observer_stop" and owner != sid):
                    continue
                # Ordered producer recovery runs before observer_start. The
                # existing lifecycle rules evaluate the gap, never a fake card.
                losses[reason] = dict(session=sid, at=at, proof=gap["id"])
                possible.discard((sid, at, digest))
                break
    # A new recorder can become relevant later, e.g. a pickup after login.
    # Save its identity for an open order, without borrowing the new session
    # just because it supplied an empty grid or a bag sample.
    candidates = {p for p in possible if sessions and p[0] not in sessions and p not in accepted}
    possible -= candidates
    route = view.get("route") or {}
    if not (route.get("outstanding") or (route.get("selection") and route.get("open"))
            or (view.get("orders") and not (view.get("collection") or {}).get("complete"))):
        candidates.clear()
    if possible or losses or candidates:
        receipt = dict(unconfirmed=[list(p) for p in sorted(possible)], gaps=losses)
        if candidates:
            receipt["candidates"] = [list(p) for p in sorted(candidates)]
        view["order_receipts"] = receipt
    return bool(in_window(possible, view, end))
