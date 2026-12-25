"""Point observations for replay. No balance, delta, source or settlement inference.

Use one History per session in recorder order. Keep the two streams separate.
The prior is the previous *delivered point* in the same bracket, not a claim
that inventory remained visible between points. Raw trace is always primary.
"""
from datetime import datetime, timedelta
from math import isfinite


_MASK = {
    "+": "stack", ".": "empty", "g": "equipment", "q": "quantity", "h": "highlighted",
    "c": "cursor", "!": "near cursor", "~": "filtered", "-": "outside capture",
    "o": "obscured", "u": "unverified vacancy", "s": "shared artwork",
    "i": "icon", "?": "unknown",
}


def _positive(n):
    return type(n) is int and n > 0


def _score(x):
    return type(x) in (float, int) and 0 < x <= 1.00001


def _index(records):
    indexed = {}
    for index, *data in records:
        if type(index) is not int or not 0 <= index < 60:
            raise ValueError("unlocated record")
        indexed[index] = data if index not in indexed else None
    return indexed


def _fact(kind="unknown", item=None, count=None, issue=None, score=None):
    return dict(kind=kind, item=item, count=count, issue=issue, score=score)


def _named(kind, item, count, issue, score):
    if (isinstance(item, str) and item and _score(score)
            and ((kind == "stack" and _positive(count) and not issue)
                 or (kind == "quantity" and count is None and isinstance(issue, str) and issue))):
        return _fact(kind, item, count, issue, score)
    return _fact(issue="invalid item")


def _bag(row):
    mask = row["mask"]
    if not isinstance(mask, str) or len(mask) != 60:
        raise ValueError("invalid mask")
    items = _index(row["items"])
    reasons = _index(row.get("reasons", ()))
    near = _index(row.get("candidates", ()))
    for i, code in enumerate(mask):
        issue = _MASK.get(code, "invalid mask")
        data = items.get(i)
        if (i in near and code != "!") or (i in reasons and code not in "qh"):
            fact = _fact(issue="conflicting evidence")
        elif code in "+qh" and data and len(data) == 3:
            item, n, score = data
            reason = reasons.get(i)
            why = reason[0] if reason and len(reason) == 1 else issue
            fact = _named("stack" if code == "+" else "quantity", item, n,
                          None if code == "+" else why, score)
        elif i in items or code in "+qh":
            fact = _fact(issue="inconsistent item")
        elif code == ".":
            fact = _fact("empty", count=0)
        elif code == "g":
            fact = _fact("equipment")
        else:
            fact = _fact(issue=issue)
        yield dict(slot=i, row=i//12+1, column=i%12+1, mask=code, **fact)


def _tab(row):
    tab = row["tab_v1"]
    layout = tab["layout"]
    if (type(layout) is not int or layout not in (1, 2) or len(tab["cells"]) != 51
            or row.get("panel") != "currency" or row.get("guard") != "Reading"
            or row.get("cursor") is not False or row.get("warning")):
        raise ValueError("invalid pair")
    seen = set()
    for x, y, fixed, kind, name, n, issue, score in tab["cells"]:
        if (not _positive(x) or not _positive(y) or (x, y) in seen
                or fixed is not None and (not isinstance(fixed, str) or not fixed)):
            raise ValueError("bad coordinate")
        seen.add((x, y))
        if kind == "empty" and name is None and type(n) is int and n == 0 and not issue:
            fact = _fact("empty", count=0)
        elif kind in ("quantity", "stack") and (fixed is None or fixed == name):
            fact = _named(kind, name, n, issue, score)
        else:
            fact = _fact(issue=issue or "unverified")
        yield dict(slot=(x, y), fixed=fixed, **fact)


def _link(cells, prior):
    for cell in cells:
        old = prior.get(cell["slot"])
        cell["prior"] = old
        cell["changed"] = None
        if old and all(x["kind"] in ("stack", "empty") for x in (old, cell)):
            cell["changed"] = (old["item"], old["count"]) != (cell["item"], cell["count"])


def _snapshot(cells):
    return {c["slot"]: {k: v for k, v in c.items() if k not in ("prior", "changed")}
            for c in cells}


class History:
    """Bounded to the last point of each source. Call reset on recorder breaks."""

    def __init__(self):
        self.last = {}
        self.watermark = {}

    def reset(self):
        self.last.clear()
        self.watermark.clear()

    def push(self, stream, event):
        if stream not in ("inventory_v1", "inventory_probe_v1"):
            raise ValueError("unknown stream")
        result = dict(stream=stream, event=event, prior_id=None, prior_utc=None,
                      cells=[], tab=[], evidence_only=True)
        prev = self.last.pop(stream, None)
        if event.get("gap"):
            return dict(result, gap=event["gap"])
        try:
            token = event["id"]
            boot, serial = token.rsplit("/", 1)
            at = datetime.fromisoformat(event["utc"])
            if (not boot or not serial.isdecimal() or int(serial) < 1
                    or at.utcoffset() != timedelta(0)):
                raise ValueError
            cells = list(_bag(event))
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            return dict(result, gap="invalid point")
        prior = self.watermark.get(stream)
        if prior and ((prior[0] == boot and prior[1] >= int(serial)) or prior[2] >= at):
            return dict(result, gap="duplicate or nonmonotonic")
        self.watermark[stream] = boot, int(serial), at
        tab, layout = [], None
        if "tab_v1" in event:
            try:
                if stream != "inventory_v1":
                    raise ValueError
                tab = list(_tab(event))
                layout = event["tab_v1"]["layout"]
            except (KeyError, TypeError, ValueError):
                result["tab_gap"] = "invalid pair"
        if event.get("tab_gap"):
            result["tab_gap"] = event["tab_gap"]
            tab, layout = [], None
        key = (boot, event.get("opening"), event.get("area"), event.get("seed"),
               event.get("panel"), event.get("panel_at_receipt"), event.get("generation"),
               event.get("loss_epoch"), layout)
        receipt = event.get("receipt")
        known = bool(event.get("area") and event.get("seed") is not None
                     and type(receipt) in (float, int) and 0 <= receipt - at.timestamp() <= 1.5
                     and not event.get("warning"))
        if not (known and prev and prev["key"] == key):
            prev = {}
        _link(cells, prev.get("bag", {}))
        _link(tab, prev.get("tab", {}))
        if known:
            self.last[stream] = dict(key=key, token=token, utc=event["utc"], bag=_snapshot(cells),
                                     tab=_snapshot(tab))
        return dict(result, cells=cells, tab=tab, prior_id=prev.get("token"),
                    prior_utc=prev.get("utc"))


def tab_samples(result):
    """Yield native-ring-shaped corroboration points for area_items._tab.

    Pass these OR the corresponding diagnostic ring rows, never sum both.
    This deliberately retains held-parent provenance. The parent remains held.
    """
    event = result["event"]
    if not result["tab"] or event.get("warning"):
        return
    at = datetime.fromisoformat(event["utc"]).timestamp()
    receipt = event.get("receipt")
    if (not event.get("area") or not event.get("seed") or type(receipt) not in (float, int)
            or not isfinite(receipt) or not 0 <= receipt-at <= 1.5):
        return
    for cell in result["tab"]:
        if cell["kind"] not in ("stack", "quantity"):
            continue
        old = cell["prior"]
        # Do not manufacture a link over suppressed, missing or out-of-scope polls.
        before = None
        if (old and old["kind"] == "stack" and old["item"] == cell["item"]
                and 0 < at - datetime.fromisoformat(result["prior_utc"]).timestamp() <= 1.5
                and int(event["id"].rsplit("/", 1)[1])
                == 1 + int(result["prior_id"].rsplit("/", 1)[1])):
            before = [old["item"], old["count"], None]
        yield at, dict(source="tab", paired=True, reader="inventory_v1/"+event["id"].split("/")[0],
                       origin=cell["slot"], item=cell["item"], value=cell["count"],
                       reason=cell["issue"], previous=before, icon_score=cell["score"],
                       held=event.get("held"), evidence_only=True, poll=event["id"])
