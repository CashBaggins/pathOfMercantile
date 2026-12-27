"""Local currency replay. No screen, wallet writes, network access or live training."""
import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import os
from pathlib import Path
from statistics import median
import time

from archive_wire import atomic, digest, now, read, save


ROOT = Path(__file__).resolve().parent
INPUTS = (
    "currency_tab.py",
    "bag_units.py",
    "bag_units.npz",
    "currency_layout.py",
    "dedicated_tabs.py",
    "dedicated_layout.json",
    "stash_coverage.py",
    "stack_marks.py",
    "stack_stencils.py",
    "stack_guard.py",
    "stack_guards.json",
    "stack_proof.py",
    "stack_proofs.json",
    "currency_slot_samples.npz",
    "currency_stack_samples.npz",
    "currency_panel_art.npz",
    "currency_extra_samples.npz",
    "currency_stack_limits.json",
    "currency_vacancies.json",
    "vacancy_proof.py",
    "vacancy_edges.npz",
)
BUCKETS = ("vacancy", "icon", "count", "changed")
CHANGES = ("lost", "disagreed", "new_hold", "new_vacancy")
PER_BUCKET = 32
MAX_REVIEWED = 256
MAX_BYTES = 16 * 1024


def revision():
    """Identify the code and calibration together, even in an uncommitted checkout."""
    from currency_tab import bag_controls

    h = hashlib.sha256()
    for name in INPUTS:
        h.update((ROOT / name).read_bytes())
    h.update(bag_controls())
    return h.hexdigest()[:16]


def _files(folder):
    if not folder.is_dir():
        return {}
    with os.scandir(folder) as entries:
        return {
            e.name: e.stat().st_mtime_ns
            for e in entries
            if e.name.endswith(".png") and e.is_file(follow_symlinks=False)
        }


def _load(path, expected=None):
    import numpy as np
    from PIL import Image

    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or (expected is not None and digest(raw) != expected):
        raise ValueError(f"Unexpected size or changed sample {path.name}")
    with Image.open(io.BytesIO(raw)) as im:
        if im.size != (68, 68) or im.mode != "RGB" or im.format != "PNG":
            raise ValueError(f"Unexpected currency crop {path.name}")
        meta = json.loads(im.info["observation"])
        return raw, meta, np.array(im)


def _replay(reader, meta, tile):
    import currency_tab as ct

    xy = tuple(meta["origin"])
    if meta["source"] in ct.dedicated_tabs.SLOTS:
        return ct.dedicated_tabs.read_slot(reader, meta["source"], xy, tile, layout=meta.get("layout", 1))[:3]
    bag = meta["source"] == "bag"
    fixed = None
    if meta["source"] == "tab":
        if xy not in ct.FLEX:
            fixed = {v: k for k, v in {**ct.FIXED, **ct.TIER_SLOTS}.items()}[xy]
    elif not bag or xy not in ct.BAG:
        raise ValueError("Unrecognized panel or position")
    return reader.read_slot(tile, xy, fixed, bag=bag)[:3]


def verified_cases(folder, reader):
    """Only explicit, hash-bound visual reviews may supply expected answers."""
    labels = read(folder / "labels.json")
    if not labels and _files(folder):
        raise ValueError("Missing visual review labels")
    if len(labels) > MAX_REVIEWED:
        raise ValueError("Reviewed sample budget exceeded")
    cases = []
    for name, label in labels.items():
        if (
            Path(name).name != name
            or not name.endswith(".png")
            or len(label["sha256"]) != 64
            or label["role"] not in ("calibration", "regression")
        ):
            raise ValueError(f"Invalid review {name}")
        item, value = label["item"], label["value"]
        if (
            value is not None
            and (not isinstance(value, int) or isinstance(value, bool) or value < 0)
            or (value and item not in reader.tracked)
            or (not value and item is not None)
        ):
            raise ValueError(f"Invalid expected label {name}")
        _, meta, tile = _load(folder / name, label["sha256"])
        got, count, issue = _replay(reader, meta, tile)
        if issue:
            result = "pass" if value is None else "held"
        elif (got, count) == (item, value) and value is not None:
            result = "pass"
        else:
            result = "unsafe"
        cases.append(
            dict(
                file=name,
                result=result,
                role=label["role"],
                source=meta["source"],
                item=item,
                value=value,
                actual=[got, count, issue],
            )
        )
    return cases


def synthetic(reader):
    """Exercise every name against its competitors, its cap and an impossible count."""
    import numpy as np
    import currency_tab as ct
    from stack_marks import LIMITS, TIERS

    failed = []
    for name in reader.tracked:
        base, tier = TIERS.get(name, (name, 1))
        tile = np.full((68, 68, 3), 28, dtype=np.uint8)
        tile[26:61, 8:61] = reader.icons[base]
        if tier > 1:
            tile[42:62, 45:65] = 0
            for i in range(tier):
                left = 59 - 6 * i
                tile[45:59, left : left + 3] = 255
        cap = LIMITS[name]
        for n in (1, cap, cap + 1) if cap < 10000 else (1, 999, 1000):
            tile[:26] = 28
            left = 7
            for digit in str(n):
                mask = reader.digits[digit]
                h, w = mask.shape
                tile[6 : 6 + h, left : left + w][mask] = 255
                left += w + 2
            got, count, issue, _ = reader.read_slot(tile, ct.BAG[0], None, bag=True)
            expected = (n, None) if n <= cap else (None, f"over limit {n}/{cap}")
            if name in ct.bag_units.references()[1]:
                # Synthetic lower icon and painted number exercise the
                # parser, but cannot identify an exchangeable quest twin.
                valid = ((count, issue) == (None, "unverified unit")
                         and reader.read_count(tile, name, panel="bag") == expected)
            else:
                valid = (count, issue) == expected
            if got != name or not valid:
                failed.append(name)
                break
    return failed


def _diagnosis(reader, meta, tile, issue):
    """Triage hints for a human. Never supply a label or change a live decision."""
    if not issue:
        return None
    if issue in ("unverified vacancy", "obscured", "shared quest artwork",
                 "unverified unit", "unit calibration"):
        return issue
    if issue.startswith(("abbreviated ", "decimal ", "over limit ")):
        return "quantity format or limit"
    # An opaque white digit cannot be present in this band. Some items have
    # no count, so only treat a dark band as a clue, never proof of occlusion.
    if tile[2:26, 4:26].min(axis=2).max() < 200:
        return "possible dimming or obstruction"
    if issue != "icon":
        return "unreadable quantity"

    import currency_tab as ct
    import stack_marks

    xy = tuple(meta["origin"])
    if meta["source"] in ct.dedicated_tabs.SLOTS:
        return "dedicated tab artwork or tier mismatch"
    if meta["source"] == "tab" and xy not in ct.FLEX:
        return "fixed artwork or tier mismatch"
    # Inspect both contenders without relaxing the live score or margin.
    _, best, other = reader._rank_icons(
        tile[20:67, 2:67], None, stack_marks.badge(tile), meta["source"] == "bag"
    )
    if best >= 0.89 and best - other < 0.018:
        return "ambiguous identity"
    if best >= 0.89:
        return "unconfirmed tier or identity"
    return "unmatched artwork or obstruction"


def _metrics(cases, rows):
    """Use only hand-checked regression labels for decision quality."""
    checked = [c for c in cases if c["role"] == "regression"]
    clear = [c for c in checked if c["value"] is not None]
    blocked = [c for c in checked if c["value"] is None]
    unsafe = [c for c in checked if c["result"] == "unsafe"]
    # An ignored slot and a returned zero both risk loss, but are distinct.
    timings = sorted(r["ms"] for r in rows)
    return dict(
        clear_cases=len(clear),
        exact=sum(c["result"] == "pass" for c in clear),
        unnecessary_holds=sum(c["result"] == "held" for c in clear),
        must_hold=len(blocked),
        correctly_held=sum(c["result"] == "pass" for c in blocked),
        false_acceptances=sum(c["actual"][1] is not None for c in unsafe),
        unsafe_omissions=sum(c["actual"][1] is None for c in unsafe),
        replay_slot_ms={
            "samples": len(timings),
            "median": round(median(timings), 3) if timings else None,
            "p95": timings[(95 * len(timings) - 1) // 100] if timings else None,
        },
    )


def _compare(reader, path):
    raw, meta, tile = _load(path)
    start = time.perf_counter()
    item, value, issue = _replay(reader, meta, tile)
    ms = round((time.perf_counter() - start) * 1000, 3)
    old = (meta.get("item"), meta.get("value"), meta.get("reason"))
    # A fixed label echoed on a failed vacancy check never established a
    # holding. Keep a newly proven zero in the review queue, separately from
    # losing a possible stack or silently ignoring an unidentified object.
    if (old[2] == "unverified vacancy" and old[1] is None
            and (item, value, issue) == (None, 0, None)):
        result = "new_vacancy"
    elif old[2]:
        result = "held" if issue else "recovered" if item and value else "lost"
    elif issue:
        result = "zero_checked" if old[1] == 0 else "new_hold"
    elif (item, value) == old[:2]:
        result = "matched" if value else "empty"
    else:
        result = "disagreed"
    fingerprint = hashlib.blake2b(tile, digest_size=12).hexdigest()
    return raw, dict(
        at=meta["utc"],
        source=meta["source"],
        origin=meta["origin"],
        reader=meta.get("reader"),
        original=old,
        replay=[item, value, issue],
        diagnosis=_diagnosis(reader, meta, tile, issue),
        result=result,
        ms=ms,
        key=fingerprint,
    )


def _retain(folder, pins, raw, row):
    """Separate bounded queues so a busy transfer cannot evict every other failure."""
    kind = row["result"]
    issue = row["replay"][2]
    if kind in CHANGES:
        bucket = "changed"
    elif kind in ("held", "zero_checked"):
        bucket = (
            "vacancy"
            if issue in ("obscured", "unverified vacancy")
            else "icon"
            if issue == "icon"
            else "count"
        )
    else:
        return
    group = {n: v for n, v in pins.items() if n.startswith(bucket + "-")}
    if any(
        (v["key"], v["source"]) == (row["key"], row["source"]) for v in group.values()
    ):
        return
    if len(group) >= PER_BUCKET:
        name = min(group, key=lambda k: group[k]["at"])
        if group[name]["at"] >= row["at"]:
            return
    else:
        name = next(
            f"{bucket}-{i:02}.png"
            for i in range(PER_BUCKET)
            if f"{bucket}-{i:02}.png" not in group
        )
    atomic(folder / name, raw)
    pins[name] = row


def _coverage(target, reader, cases, rows, failed):
    import currency_tab as ct

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Label",
            "Synthetic pass",
            "Reviewed bag",
            "Reviewed tab",
            "Ring sightings",
            "Fixed empty reference",
            "Vacancy checks",
            "Reviewed dedicated",
            "Essence empty reference",
            "Fixed vacancy paths",
        ]
    )
    fixed = {**ct.FIXED, **ct.TIER_SLOTS}
    # Edge repair needs an existing approved digest. A reviewed silhouette
    # is an independent route, even when a particular exact variant is absent.
    edges = ct.vacancy_proof._profiles()
    paths = {}
    for name in fixed:
        keys = (reader.empty_tiers.get(name), ct.VACANCIES["fixed"].get(name),
                *ct.VACANCIES.get("fixed_variants", {}).get(name, ()))
        methods = ["exact"] if any(keys) else []
        if any(key in edges for key in keys):
            methods.append("edge")
        if ct.VACANCIES.get("silhouettes", {}).get(name):
            methods.append("silhouette")
        paths[name] = "+".join(methods)
    checks = Counter(
        tuple(r["origin"])
        for r in rows
        if r["source"] == "tab" and r["replay"][2] == "unverified vacancy"
    )
    reviewed = Counter(
        (case["item"], case["source"])
        for case in cases
        if case["result"] == "pass" and case["role"] == "regression" and case["item"]
    )
    sightings = Counter(
        r["replay"][0] for r in rows if r["replay"][1] and not r["replay"][2]
    )
    for name in sorted(reader.tracked):
        writer.writerow(
            [
                name,
                name not in failed,
                reviewed[name, "bag"],
                reviewed[name, "tab"],
                sightings[name],
                ("ready" if paths[name] else "needed") if name in fixed else "",
                checks[fixed[name]] if name in fixed else "",
                sum(reviewed[name, group] for group in ct.dedicated_tabs.SLOTS),
                ("ready" if name in ct.dedicated_tabs.LAYOUT["essence"]["vacant"] else "needed")
                if name in ct.dedicated_tabs.GROUPS["essence"] else "",
                paths.get(name, ""),
            ]
        )
    atomic(target, output.getvalue().encode("utf-8"))
    return len({name for name, panel in reviewed}), sum(not value for value in paths.values())


def refresh(profile, *, force=False):
    """Runs after scheduled desktop sync. No OpenCV startup when inputs are unchanged."""
    live = profile / "live"
    ring = live / "capture-evidence" / "currency"
    dest = live / "currency-validation"
    reviewed = dest / "reviewed"
    pins = dest / "examples"
    if not force and (not ring.is_dir() or os.getenv("POM_CAPTURE_EVIDENCE") == "0"):
        return None
    start = time.perf_counter()
    stamps = _files(ring)
    inputs = [
        ROOT / n
        for n in (
            *INPUTS,
            "currency_validation.py",
            "currency_catalog.py",
            "currency_catalog_exceptions.json",
            "currency_extras.json",
            "currency_gold_lookup.json",
            "ascan_settings.py",
        )
    ]
    labels = reviewed / "labels.json"
    if labels.exists():
        inputs.append(labels)
    marker = dict(
        ring=stamps,
        reviews=_files(reviewed),
        pins=_files(pins),
        code={p.name: p.stat().st_mtime_ns for p in inputs},
    )
    previous = read(dest / "marker.json")
    if (
        not force
        and marker == previous
        and (dest / "report.json").exists()
        and (dest / "coverage.csv").exists()
    ):
        return None
    import cv2
    import currency_catalog
    from currency_tab import Reader

    reader = Reader()
    version = revision()
    state = read(dest / "report.json")
    reset = (
        force
        or state.get("reader") != version
        or marker["code"] != previous.get("code")
        or not (dest / "coverage.csv").exists()
    )
    failed = synthetic(reader) if reset else state["synthetic_failures"]
    errors = currency_catalog.audit() if reset else state["catalog_errors"]
    cases = verified_cases(reviewed, reader)
    kept = {}
    for name, stamp in marker["pins"].items():
        if name.partition("-")[0] not in BUCKETS:
            continue
        if (
            not reset
            and previous.get("pins", {}).get(name) == stamp
            and name in state["examples"]
        ):
            kept[name] = state["examples"][name]
        else:
            kept[name] = _compare(reader, pins / name)[1]
    results = {}
    invalid = {}
    for name in sorted(stamps, key=stamps.get):
        if (
            not reset
            and previous.get("ring", {}).get(name) == stamps[name]
            and name in state["samples"]
        ):
            results[name] = state["samples"][name]
            continue
        try:
            raw, row = _compare(reader, ring / name)
        except (OSError, ValueError, KeyError, cv2.error) as error:
            invalid[name] = str(error)[:180]
            continue
        results[name] = row
        _retain(pins, kept, raw, row)
    verified, missing_empty = _coverage(
        dest / "coverage.csv", reader, cases, results.values(), failed
    )
    counts = Counter(r["result"] for r in results.values())
    problems = [c for c in cases if c["result"] != "pass"]
    issues = Counter(r["replay"][2] for r in results.values() if r["replay"][2])
    summary = dict(
        at=now().isoformat(),
        reader=version,
        catalogued=len(reader.tracked),
        synthetic=len(reader.tracked) - len(failed),
        verified=verified,
        missing_empty_references=missing_empty,
        reviewed=len(cases),
        failures=len(problems),
        counts=dict(counts),
        metrics=_metrics(cases, results.values()),
        triage=dict(
            Counter(r["diagnosis"] for r in results.values() if r["diagnosis"])
        ),
        catalog_errors=len(errors),
        holds=dict(issues),
        retained=len(kept),
        retained_changes=sum(r["result"] in CHANGES for r in kept.values()),
        invalid=len(invalid),
        elapsed=round(time.perf_counter() - start, 3),
    )
    save(
        dest / "report.json",
        dict(
            reader=version,
            summary=summary,
            catalog_errors=errors,
            synthetic_failures=failed,
            reviewed=cases,
            invalid=invalid,
            samples=results,
            examples=kept,
        ),
    )
    marker["pins"] = _files(pins)
    save(dest / "marker.json", marker)
    return summary


def scheduled(profile):
    """Keep a local error visible without ever invalidating an archive receipt."""
    if os.getenv("POM_CAPTURE_EVIDENCE") == "0":
        return
    error_file = profile / "live" / "currency-validation" / "error.json"
    try:
        summary = refresh(profile, force=error_file.exists())
        if summary is not None:
            error_file.unlink(missing_ok=True)
    except Exception as error:
        save(error_file, dict(at=now().isoformat(), error=str(error)[:300]))
        raise


def _needs_review(summary):
    return bool(
        summary["failures"]
        or summary["invalid"]
        or summary["catalog_errors"]
        or summary["synthetic"] != summary["catalogued"]
        or summary.get("retained_changes")
        or any(summary["counts"].get(k) for k in CHANGES)
    )


def status(profile):
    folder = profile / "live" / "currency-validation"
    problem = read(folder / "error.json")
    if problem:
        return f"Currency validation incomplete | {problem['error']}"
    summary = read(folder / "report.json").get("summary")
    if not summary:
        return "Currency validation awaiting samples"
    check = _needs_review(summary)
    flag = "CHECK" if check else "OK" if summary["reviewed"] else "no reviewed cases"
    return (
        f"Currency validation {flag} | {summary['synthetic']}/{summary['catalogued']} synthetic"
        f" | {summary['verified']} visually verified labels"
        f" | {summary['failures']}/{summary['reviewed']} reviewed cases failed"
        f" | {sum(summary['holds'].values())} held crops"
    )


def main():
    from ascan_settings import PROFILE

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--refresh", action="store_true", help="recheck the complete private sample set"
    )
    parser.add_argument(
        "--check-reviewed",
        action="store_true",
        help="test only manually reviewed cases",
    )
    args = parser.parse_args()
    folder = PROFILE / "live" / "currency-validation"
    if args.check_reviewed:
        from currency_tab import Reader

        cases = verified_cases(folder / "reviewed", Reader())
        problems = [c for c in cases if c["result"] != "pass"]
        for case in problems:
            print(case)
        print(
            f"Reviewed currency samples: {len(cases)} checked, {len(problems)} failed."
        )
        return int(bool(problems))
    if args.refresh:
        refresh(PROFILE, force=True)
        (folder / "error.json").unlink(missing_ok=True)
    print(status(PROFILE))
    data = read(folder / "report.json")
    if not data:
        raise SystemExit("No report yet. Run with --refresh.")
    print(json.dumps(data["summary"], indent=2))
    print(folder / "coverage.csv")
    for case in data["reviewed"]:
        if case["result"] != "pass":
            print(case)
    for name, row in data["examples"].items():
        if row["result"] in CHANGES:
            print(name, row["result"], row["original"], "->", row["replay"])
    return int(_needs_review(data["summary"]) or (folder / "error.json").exists())


if __name__ == "__main__":
    raise SystemExit(main())
