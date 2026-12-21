"""Optional summaries of consecutive, unchanged pixels. No order matching."""
from datetime import datetime


def sightings(packets, *, max_interval=11):
    """Yield first and last sampled times per uninterrupted matching tile.

    Raw packets remain authoritative. Even identical tiles may belong to
    different orders. A gap, movement, unreadable card or changed pixel starts
    a new observation. Memory is bounded by the number of slots on screen.
    """
    if max_interval <= 0:
        raise ValueError("Positive sampling bound required")
    active = {}
    previous = None
    for packet in packets:
        at = datetime.fromisoformat(packet["at"])
        if at.tzinfo is None:
            raise ValueError("UTC offset required")
        elapsed = (at - previous).total_seconds() if previous else None
        reset = (elapsed is not None and not 0 <= elapsed <= max_interval) or any(
            g["reason"] != "partial_card" for g in packet["gaps"]
        )
        previous = at
        current = {}
        for c in packet["cards"]:
            key = (
                packet["session"],
                c["calibration"],
                packet["layout"],
                tuple(c["xywh"]),
                c["card_digest"],
            )
            broken = c["occluded"] or any(
                v != "visible" for v in c["field_visibility"].values()
            )
            span = None if reset or broken else active.pop(key, None)
            if span is None:
                span = dict(
                    session=packet["session"],
                    slot=c["slot"],
                    layout=packet["layout"],
                    first_seen_utc=packet["at"],
                    first_frame=packet["digest"],
                    card_digest=c["card_digest"],
                    samples=0,
                )
            span.update(
                last_seen_utc=packet["at"],
                last_frame=packet["digest"],
                samples=span["samples"] + 1,
            )
            if broken:
                yield span
            else:
                current[key] = span
        yield from active.values()
        active = current
    yield from active.values()
