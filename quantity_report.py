"""Offline paired assessment. By default never open the reserved session."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
from statistics import median

from ascan_settings import PROFILE
from stack_marks import TIERS


def records(folder):
    for file in sorted(folder.glob("???.jsonl"), key=lambda f: f.stat().st_mtime_ns):
        with file.open("rb") as source:
            for line in source:
                try:
                    yield json.loads(line)
                except ValueError:
                    yield {"kind": "gap"}  # incomplete tail or crash


def pixels(folder, row):
    """Do not bind a recycled ring slot to an older assessment."""
    name = row["crop"]
    if len(name) != 7 or not name[:3].isdigit() or name[3:] != ".rgb":
        raise ValueError("Invalid crop index")
    try:
        raw = (folder/name).read_bytes()
    except OSError:
        return None
    if len(raw) == 68*68*3 and hashlib.sha256(raw).hexdigest() == row["rgb"]:
        return raw


def _labelled(row, labels, counts):
    """Labels are blinded human observations keyed by RGB SHA-256, never predictions."""
    label = labels.get(row["rgb"])
    if not label or label.get("reviewers", 0) < 2:
        counts["unreviewed"] += 1
        return False
    expected = label.get("quantity")
    item = label.get("item")
    if expected is not None and (type(expected) is not int or expected < 0 or
                                 bool(expected) != bool(item)):
        raise ValueError("Invalid review label")
    base_item, base_n, reason, _ = row["baseline"]
    result = row["result"]
    if not reason and base_n is not None and (base_item, base_n) != (item, expected):
        counts["baseline error" if expected is not None else "baseline accepted unresolved"] += 1
    if result.get("quantity") is not None and result["quantity"] != expected:
        counts["unsupported or wrong glyph reading"] += 1
    n = result.get("candidate")
    if n is None:
        counts["abstained"] += 1
        return False
    if expected is None:
        counts["unsafe acceptance on unresolved pixels"] += 1
        return False
    got = result["identity"]
    if (got, n) != (item, expected):
        if n == 0:
            problem = "false zero"
        elif expected == 0:
            problem = "false occupied"
        elif got != item:
            problem = "wrong tier" if TIERS.get(got, (got,))[0] == TIERS.get(item, (item,))[0] else "wrong item"
        else:
            problem = "wrong quantity"
        counts[problem] += 1
        return False
    if reason and result["status"] == "alternative":
        counts["verified recoveries"] += 1
        return True
    counts["supported number only" if result["status"] == "quantity only" else "agreement"] += 1
    return False


def summary(rows, labels=None):
    labels = labels or {}
    tiles, reviews, refresh = Counter(), Counter(), Counter()
    checks, times = [], []
    by_id, verified, distinct, reviewed_groups = {}, set(), set(), set()
    for row in rows:
        if row["kind"] == "check":
            checks.append(row)
            continue
        if row["kind"] != "tile":
            tiles["journal gaps"] += 1
            continue
        by_id[row["id"]] = row
        times.append(row["latency_ms"])
        key = (row["source"], row["layout"], tuple(row["xy"]), row["rgb"])
        first = key not in distinct
        if first:
            distinct.add(key)
            tiles[row["sample"]+" / "+row["result"]["status"]] += 1
        label = labels.get(row["rgb"], {})
        # Report repeated combinations once, without dropping any observed
        # error on a different crop. Never count those as independent trials.
        if first and label.get("reviewers", 0) >= 2 and label.get("quantity"):
            reviewed_groups.add((label["item"], label["quantity"]))
        if _labelled(row, labels, reviews if first else Counter()):
            verified.add(row["id"])
    # Production groups equal pairs. Each attempt can yield at most one
    # confirmed check. Never splice two visits or invent missing blockers.
    waiting, delays = {}, []
    attempts = set()
    for row in sorted(checks, key=lambda c:c["utc"]):
        key = row["run"], row["visit"], row["panel"]
        if row["matches"] == 1:
            refresh["attempts"] += 1
            attempts.add(key)
            continue
        if key not in attempts:
            refresh["orphan confirmations"] += 1
            continue
        attempts.remove(key)
        refresh["stable checks"] += 1
        if row["confirmed"] and not row["unknown"] and not row["warnings"]:
            refresh["production complete"] += 1
            if key in waiting:
                delays.append((datetime.fromisoformat(row["utc"])-waiting.pop(key)).total_seconds())
            continue
        ids = row["blockers"]
        if row["veto"] or not ids:
            refresh["other safeguards"] += 1
            continue
        if (not row["stable"] or len(ids) != len(set(ids)) or
                any(i not in by_id or by_id[i]["visit"] != row["visit"] or
                    not by_id[i]["paired"] for i in ids)):
            refresh["insufficient evidence"] += 1
            continue
        if all(by_id[i]["result"]["status"] == "alternative" for i in ids):
            refresh["possible additional complete reads"] += 1
            if verified.issuperset(ids):
                refresh["all blockers visually verified"] += 1
            waiting.setdefault(key, datetime.fromisoformat(row["utc"]))
    refresh["interrupted before confirmation"] = refresh["attempts"] - refresh["stable checks"]
    refresh["no later confirmation in visit"] = len(waiting)
    total = refresh["stable checks"]
    success = refresh["production complete"]
    return dict(distinct_tiles=dict(tiles), reviews=dict(reviews), wallet=dict(refresh),
                distinct_reviewed_item_counts=len(reviewed_groups),
                observed_fraction=success/total if total else None,
                optical_upper_bound=(success+refresh["possible additional complete reads"])/total if total else None,
                median_seconds_to_next_valid_pair=median(delays) if delays else None,
                median_probe_ms=median(times) if times else None)


def report(folder, labels=None):
    groups = defaultdict(list)
    for row in records(folder):
        key = tuple(row.get(k) for k in ("reader", "model", "calibration", "session"))
        groups[key].append(row)
    return [dict(revision=key, **summary(rows, labels)) for key, rows in groups.items()]


def blind(folder, dest):
    """Prepare de-duplicated pixels for transcription, without names or reader results."""
    from PIL import Image
    dest.mkdir(parents=True, exist_ok=False)
    for row in records(folder):
        if row["kind"] == "tile" and (raw := pixels(folder, row)):
            target = dest/(row["rgb"]+".png")
            if not target.exists():
                Image.frombytes("RGB", (68, 68), raw).save(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROFILE/"live/quantity-shadow")
    parser.add_argument("--sealed", action="store_true", help="Explicitly open the reserved cohort")
    parser.add_argument("--blind", type=Path, help="New private folder for blind transcription only")
    parser.add_argument("--labels", type=Path, help="Adjudicated RGB-keyed JSON")
    args = parser.parse_args()
    folder = args.root/("sealed" if args.sealed else "study")
    if args.blind:
        blind(folder, args.blind)
    else:
        if args.sealed and not args.labels:
            parser.error("Transcribe with --blind first, then supply --labels")
        print(json.dumps(report(folder, json.loads(args.labels.read_bytes()) if args.labels else None),
                         indent=2))
