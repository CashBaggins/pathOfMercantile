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


def check(panels, prior, view, end, alert, cache):
    """Resolve only against evidence actually linked to this consumer.

    A witnessed admission is saved with the private projection. A blank health
    file, idle writer or a later commit number never answers that admission.
    Keep only unresolved keys and one example per kind of terminal loss.
    """
    previous = prior.get("order_receipts", {})
    possible = in_window(panels, view, end)
    possible.update(tuple(p) for p in previous.get("unconfirmed", ()))
    # Do not create a second claim from the coarser heartbeat, or
    # accidentally let that witness replace an exact identity.
    for sid, at, digest in tuple(possible):
        if digest:
            possible.discard((sid, at, ""))
    losses = previous.get("gaps", {}).copy()
    if possible and cache:
        start = view["alert_utc"]
        sessions = set(view.get("sessions", ()))
        if sid := _mapping(alert.get("gold_read")).get("session"):
            sessions.add(sid)
        _, intervals, readings = cache
        for (sid, begin), row in intervals.items():
            if begin <= end and row["at"] >= start:
                sessions.add(sid)
        # Resolve exact identities before considering any later break. A late
        # recovery may have imported a panel and the restart in one batch.
        breaks = []
        for row in readings:
            if row["kind"] == "panel":
                sid = row["facts"]["session"]
                if start <= row["at"] <= end:
                    sessions.add(sid)
                possible.discard((sid, row["at"], ""))
                possible.discard((sid, row["at"], row["ref"].rsplit("/", 1)[-1]))
            elif row["kind"] == "gap" and row["source"] == "exchange_spool":
                reason = row["facts"].get("reason")
                if reason in ("recognition_failed", "observer_start", "observer_stop", "expired"):
                    breaks.append((reason, row))
        for sid, at, digest in sorted(possible):
            if sessions and sid not in sessions:
                possible.discard((sid, at, digest))
                continue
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
    if possible or losses:
        view["order_receipts"] = dict(unconfirmed=[list(p) for p in sorted(possible)], gaps=losses)
    return any(view["alert_utc"] <= at <= end for _, at, _ in possible)
