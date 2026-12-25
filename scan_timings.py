"""Offline review of trace directories. Compare labeled runs on like-for-like plans."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median


def traces(folders):
    rows = defaultdict(dict)
    for folder in folders:
        for file in Path(folder).glob("*.json"):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                run = data["run"]
                key = tuple(run[k] for k in ("league", "session", "last_scan_id", "capture_id", "service"))
                if key[3] and isinstance(data["events"], list):
                    rows[key][file.name] = data
            except (ValueError, OSError, KeyError, TypeError):
                continue
    return rows


def intervals(files):
    stamps = defaultdict(list)
    for name, data in files.items():
        for e in data["events"]:
            stamps[e["event"], e["lot"]].append((name, e))

    def elapsed(a, b, lot=None):
        first, last = stamps.get((a, lot), []), stamps.get((b, lot), [])
        if len(first) != 1 or len(last) != 1:
            return None  # Retry or missing stage. Inspect raw events separately.
        axis = "mono_ns" if first[0][0] == last[0][0] else "utc_ns"
        return round((last[0][1][axis] - first[0][1][axis]) / 1e6, 3)

    lots = sorted({lot for name, lot in stamps if name in ("image_published", "empty_archived")})
    last = lots[-1] if lots else None

    def since_last(event):
        if last:
            start = "image_published" if ("image_published", last) in stamps else "empty_archived"
            t, end = stamps[start, last], stamps.get((event, None), [])
            if len(t) == len(end) == 1:
                return round((end[0][1]["utc_ns"] - t[0][1]["utc_ns"]) / 1e6, 3)

    return dict(
        last_lot=last, captured=len(lots),
        image_to_seen_utc=elapsed("image_published", "png_seen", last),
        queue=elapsed("png_seen", "job_start", last),
        stability_and_checks=elapsed("job_start", "ocr_start", last),
        ocr=elapsed("ocr_start", "ocr_end", last),
        archive=elapsed("ocr_end", "job_archived", last),
        closing=elapsed("closing_exchange", "close_sequence_ended"),
        signal=elapsed("signal_start", "signal_published"),
        signal_to_receipt_utc=elapsed("signal_published", "receipt"),
        receipt_read=elapsed("poll", "receipt"),
        verification=elapsed("verifying", "coverage_saved"),
        setup=elapsed("coverage_saved", "sizing"),
        sizing=elapsed("sizing", "revalidating"),
        revalidation=elapsed("revalidating", "revalidated"),
        publishing=elapsed("publishing", "alert_published"),
        read_to_canvas=elapsed("alert_read", "canvas_submitted"),
        last_to_alert_utc=since_last("alert_published"),
        last_to_canvas_utc=since_last("canvas_submitted"),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    for label in ("wifi", "wired"):
        parser.add_argument("--" + label, nargs="+", default=[], metavar="CAPTURE_ID")
    args = parser.parse_args()
    if set(args.wifi) & set(args.wired):
        parser.error("Use a single link type per capture.")
    print("Milliseconds. *_utc joins clocks with unknown offset. Blank stages are unresolved.")
    groups = defaultdict(list)
    for key, files in sorted(traces(args.folders).items()):
        label = "wifi" if key[3] in args.wifi else "wired" if key[3] in args.wired else "unknown"
        values = intervals(files)
        print(*key[:4], label, json.dumps(values))
        if label != "unknown":
            groups[label, values["captured"]].append(values)
    for (label, count), samples in sorted(groups.items()):
        print(label, count, "captures per run, median ms (sample count)")
        for k in list(samples[0])[2:]:
            vals = [s[k] for s in samples if s[k] is not None]
            if vals:
                print(f"  {k}  {median(vals):.1f} ({len(vals)})")


if __name__ == "__main__":
    main()
