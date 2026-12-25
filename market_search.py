"""Desktop-only search documents. Never carry predictions, limits or order instructions forward."""
import csv
from pathlib import Path

import scan_planner as planner
import scan_protocol as protocol


def repair(report):
    """A new editable search. Include crosses held back by an absent mark."""
    gaps = [item["pair"] for item in report["markets"] if item["status"] != "verified"]
    if report["status"] != "partial" or not gaps:
        raise ValueError("No missing markets to repair.")
    # Keep original direct-sale alternatives between repair currencies. Otherwise
    # repairing two gaps together could accidentally drop the sale benchmark.
    names = {name for pair in gaps for name in pair} | {planner.DIV}
    supporting = [m["pair"] for m in report["markets"] if set(m["pair"]) <= names]
    return document(f"Repair scan {report['scan_id']}", supporting,
                    reason="Recapture missing markets, affected crosses and their price comparisons.")


def document(title, pairs, pinned=(), reason="", excluded=(), exclude_pairs=()):
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 96:
        raise ValueError("Give the search a name of 1–96 characters.")
    choices, pins = planner.normalize(pairs), planner.normalize(pinned)
    if not pins <= choices:
        raise ValueError("Unknown pinned market.")
    if any(not isinstance(n, str) or not n.strip() for n in excluded):
        raise ValueError("Invalid currency exclusion")
    blocked = planner.normalize(exclude_pairs)
    full = choices | {(planner.DIV, c) for p in choices for c in p if c != planner.DIV}
    if full & blocked or any(set(p).intersection(excluded) for p in full):
        raise ValueError("Excluded market or required mark. Restore it first.")
    doc = dict(
        title=title.strip(),
        reason=str(reason),
        pairs=[list(p) for p in sorted(choices)],
        pinned=[list(p) for p in sorted(pins)],
    )
    if excluded:
        doc["excluded"] = sorted(set(excluded))
    if blocked:
        doc["exclude_pairs"] = [list(p) for p in sorted(blocked)]
    return doc


def from_suggestion(item):
    if not isinstance(item, dict) or not isinstance(item.get("pairs"), list) or not item["pairs"]:
        raise ValueError("Invalid discovery suggestion")
    return document(item["title"], item["pairs"], reason=item.get("reason", ""))


def swap(doc, old, new):
    names = {c for pair in doc["pairs"] for c in pair}
    if old not in names or old == new:
        raise ValueError("Select an existing currency and a different replacement.")

    def replace(pairs):
        return [[{old: new, new: old}.get(c, c) for c in pair] for pair in pairs]

    return document(
        doc["title"],
        replace(doc["pairs"]),
        replace(doc["pinned"]),
        doc["reason"],
        doc.get("excluded", ()),
        doc.get("exclude_pairs", ()),
    )


def preferences(doc):
    return dict(
        pin_pairs=doc.get("pinned", ()),
        excluded=doc.get("excluded", ()),
        exclude_pairs=doc.get("exclude_pairs", ()),
    )


def adapt(doc, prefs):
    """Apply the editor's constraints to a suggestion. Never drop requested pins."""
    pins = planner.normalize(prefs["pin_pairs"])
    blocked = planner.normalize(prefs["exclude_pairs"])
    banned = set(prefs["excluded"]) | {y for x, y in blocked if x == planner.DIV}
    pairs = {p for p in planner.normalize(doc["pairs"]) if not banned.intersection(p)} - blocked
    return document(doc["title"], pairs | pins, pins, doc["reason"], prefs["excluded"], blocked)


def rotations(supported, history, signals=()):
    """Keep the six-book Vaal comparison and rotate just one two-book experiment."""
    d, e, c = planner.ANCHORS
    v = planner.VAAL
    base = {(d, e), (d, c), (c, e), (d, v), (e, v), (c, v)}
    if not {d, e, c, v} <= supported:
        return []
    previous = [planner.normalize(doc["pairs"]) for doc in history]
    reasons = {
        "Orb of Annulment": "Test removal demand",
        "Perfect Exalted Orb": "High-tier affix crafting",
        "Perfect Chaos Orb": "High-tier reroll demand",
        "Liquid Disgust": "Liquid Emotion demand",
        "Diluted Liquid Guilt": "Liquid Emotion demand",
    }
    for item in sorted(supported):
        if item.startswith("Omen of "):
            reasons[item] = "Crafting Omen demand"
    activity = {row["item"]: row for row in signals if row.get("supported")}

    def recency(name):
        return next((i for i, scope in enumerate(previous) if {(d, name), (e, name)} <= scope), len(previous))

    # Prefer untested probes. Keep the first three experiments stable, then
    # give active supported Omens precedence over unmeasured ones.
    def order(name):
        signal = activity.get(name, {})
        return (
            -recency(name),
            0 if name in list(reasons)[:3] else 1 if name.startswith("Omen") else 2,
            -signal.get("hours", 0) if name.startswith("Omen") else 0,
        )

    docs = []
    for name in sorted(reasons.keys() & supported, key=lambda n: (order(n), list(reasons).index(n))):
        signal = activity.get(name)
        reason = reasons[name] + " vs Div and Ex"
        if signal:
            reason += (
                f" · {signal['hours']}/24 active hours · {len(signal['sized_scans'])}/{len(signal['observed_scans'])} sized"
                if signal["observed_scans"]
                else f" · {signal['hours']}/24 active hours · Untested"
            )
        else:
            reason += " · " + ("Previously scanned" if recency(name) < len(previous) else "New probe")
        docs.append(document("Vaal + " + planner.label(name), base | {(d, name), (e, name)}, reason=reason))
    return docs


def issues(pairs, selectors, fees):
    for name in sorted({c for pair in pairs for c in pair}):
        gaps = []
        if name not in selectors:
            gaps.append("selector")
        if name not in fees:
            gaps.append("fee")
        if gaps:
            yield f"{name} needs {' and '.join(gaps)}"


def history(profile, shared=None):
    """Full recorded requests first. For older scans only observed pairs may survive."""
    collection = {}
    for path in (profile / "live" / "plans").glob("desk-*.json"):
        if "." in path.stem:
            continue
        try:
            entry = protocol.read(path)
            request, scan = entry["request"], entry["scan_id"]
            draft = request.get("draft") or {}
            report = protocol.read(path.with_suffix(".coverage.json"), {})
            label = (f"Partial {report['verified']}/{report['requested']} · "
                     if report.get("status") == "partial" else "")
            if report.get("status") == "early_stop":
                label = f"Stopped at {report['handoff']['boundary']}/{report['requested']} · "
            title = f"Scan {scan} · {label}{draft.get('title') or request['mode']}"
            collection[int(scan)] = document(
                title[:96],
                draft.get("pairs", request["pairs"]) if not request.get("source") else request["pairs"],
                draft.get("pinned", ()),
                "Reopened as discovery with the original markets.",
            )
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            continue
    if shared:
        older = {}
        try:
            with (shared / "market_data.csv").open(encoding="utf-8-sig", newline="") as stream:
                for row in csv.DictReader(stream):
                    try:
                        scan = int(row["scan_id"])
                        if scan not in collection:
                            pair = planner.normalize([(row["currency_have"], row["currency_want"])])
                            older.setdefault(scan, set()).update(pair)
                    except (ValueError, TypeError, KeyError):
                        continue
        except (OSError, csv.Error, UnicodeError):
            pass
        for scan, pairs in older.items():
            collection[scan] = document(
                f"Scan {scan} · observed",
                pairs,
                reason="Only recorded markets are known. Check for missing pairs.",
            )
    return [collection[k] for k in sorted(collection, reverse=True)]


class Library:
    def __init__(self, profile):
        self.path = Path(profile) / "live" / "market-searches.json"

    def load(self):
        data = protocol.read(self.path, {})
        if any(not isinstance(d, dict) or name != d.get("title") for name, d in data.items()):
            raise ValueError("Invalid search library. Existing file preserved.")
        try:
            for doc in data.values():
                if document(**doc) != doc:
                    raise ValueError("Invalid saved search")
        except TypeError as exc:
            raise ValueError("Invalid saved search") from exc
        return data

    def save(self, doc, replacing=None):
        """Rename/update only the version opened by this editor; never overwrite a namesake."""
        data = self.load()
        clean = document(**doc)
        if not clean["pairs"]:
            raise ValueError("Add a market before saving.")
        if replacing is not None:
            if data.get(replacing["title"]) != replacing:
                raise ValueError("Saved version changed. Reopen it first.")
            del data[replacing["title"]]
        if any(key.casefold() == clean["title"].casefold() for key in data):
            raise ValueError("Name already exists. Choose another or open it to edit.")
        data[clean["title"]] = clean
        self.path.parent.mkdir(parents=True, exist_ok=True)
        protocol.write(self.path, data)
        return clean
