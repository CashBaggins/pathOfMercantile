"""Desktop-only search documents. Never carry predictions, limits or order instructions forward."""
import csv
from pathlib import Path

import scan_planner as planner
import scan_protocol as protocol


def document(title, pairs, pinned=(), reason=""):
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 96:
        raise ValueError("Give the search a name of 1–96 characters.")
    choices, pins = planner.normalize(pairs), planner.normalize(pinned)
    if not pins <= choices:
        raise ValueError("Unknown pinned market.")
    return dict(
        title=title.strip(),
        reason=str(reason),
        pairs=[list(p) for p in sorted(choices)],
        pinned=[list(p) for p in sorted(pins)],
    )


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

    return document(doc["title"], replace(doc["pairs"]), replace(doc["pinned"]))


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
            title = f"Scan {scan} · {draft.get('title') or request['mode']}"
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
