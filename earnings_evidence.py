"""Financial use of recognized facts. No pixels, recognition or balance writes."""
from bisect import bisect_right
from earnings import canonical
from earnings_shadow import digest


def _empty(f):
    # A lower bound or an occluded merchant grid cannot establish an empty tab.
    return (
        f.get("native") is True
        and f.get("visible") is True
        and isinstance(f.get("native_bag"), dict)
        and f.get("problems") == []
        and f.get("controls", {}).get("bag", 0) >= 0.70
        and isinstance(f.get("items"), list)
        and all(i.get("side") == "bag" and not i.get("reason") for i in f["items"])
    )


def settlement_evidence(samples, events):
    """Identify conservative, within-stream observation windows for inferred settlement.

    No implied opening zero on a new session. An empty pair must have the same
    native inventory and independent times. Every collection still needs the
    producer's accepted four-panel transition and the ledger's amount tests.
    """
    anchors = []
    spans = []
    previous = None
    occupied = False
    for f in sorted(samples, key=lambda x: (x["t"], x["id"])):
        t = f["t"]
        if f["kind"] == "gap":
            previous = None
            occupied = False
            spans.append([t, t, True])
        elif f["kind"] == "notice":
            end = max(t, f.get("through", t))
            if spans and not spans[-1][2] and t - spans[-1][1] <= 1.6:
                spans[-1][1] = max(end, spans[-1][1])
            else:
                spans.append([t, end, False])
        elif f["kind"] == "balance":
            if not _empty(f):
                previous = None
                occupied = False
                continue
            if (
                previous
                and 0.06 <= t - previous["t"] <= 0.55
                and previous["native_bag"] == f["native_bag"]
                and not occupied
            ):
                proof = [x["id"] + "/empty" for x in (previous, f)]
                anchors.append(
                    dict(id="empty-" + digest(canonical(proof)), t=t, proof=proof)
                )
                occupied = True
            previous = f
    if not anchors:
        return {}
    starts = [s[0] for s in spans]
    times = [a["t"] for a in anchors]
    windows = {}
    for e in events:
        if e["kind"] != "collection" or e.get("status") != "clear":
            continue
        opened = e["evidence"].get("earliest", e["t"])
        j = bisect_right(times, opened) - 1
        if j < 0:
            continue
        anchor = anchors[j]
        i = bisect_right(starts, anchor["t"]) - 1
        if (
            i >= 0
            and not spans[i][2]
            and spans[i][1] >= e["evidence"].get("confirmed", e["t"])
        ):
            windows[e["id"]] = anchor["id"]
    return dict(anchors=anchors, windows=windows)


def project(events, streams, wallet):
    """Join immutable producer IDs (possibly suffixed) to the actual game session."""
    result = []
    for e in events:
        source = streams.get(e["session"])
        if source and (e.get("evidence") or {}).get("stream") == "live/" + e["session"]:
            window = source.get("settlement", {}).get("windows", {}).get(e["id"])
            if window:
                e = dict(e, continuous_from=window)
            e = dict(e, session=source["gold_session"], producer=e["session"])
        result.append(e)
    for sid, source in streams.items():
        for row in source.get("settlement", {}).get("anchors", []):
            result.append(
                dict(
                    row,
                    v=1,
                    account=wallet[0],
                    league=wallet[1],
                    producer=sid,
                    session=source["gold_session"],
                    kind="merchant_empty",
                    full_tab=True,
                    status="clear",
                    evidence=dict(stream="live/" + sid),
                )
            )
    return result
