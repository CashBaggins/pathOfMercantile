"""Offline full-name suggestions from private selector strips. No launch or registry writes."""
import argparse
from collections import defaultdict
import csv
import io
import json
import os
from pathlib import Path
import re
import subprocess

import cv2
import numpy as np
from PIL import Image

from exchange_labels import HEIGHT, WIDTH, lettering, matches

ROOT = Path(__file__).resolve().parent
PAGE = re.compile(r"(want|have)-(essences|delirium|other|all)-[0-9a-f]{20}\.png")


def cells(pixels):
    """Yield complete cells with top rules. Ignore partial rows at scroll edges."""
    if pixels.shape != (988, 708):
        raise ValueError("Unexpected selector strip shape")
    for col, native in enumerate(np.hsplit(pixels, 3)):
        band = cv2.resize(native, (177, 741), interpolation=cv2.INTER_AREA)
        interior = band[:, 6:-6]
        med = np.median(interior, axis=1)
        # The rows before a cell can contain section text. Require a uniform
        # horizontal rule immediately followed by the dark label background.
        spread = np.std(interior, axis=1)
        last = -HEIGHT
        for y in range(1, len(band) - HEIGHT + 1):
            if y - last < HEIGHT or med[y - 1] < 125 or spread[y - 1] > 20:
                continue
            if med[y] >= 125 or med[y - 1] - med[y] < 25:
                continue
            # Section headings span the columns and can otherwise hide
            # the actual row just below. Cell text has a left margin.
            if (band[y : y + HEIGHT, :2] > 174).sum() > 4:
                continue
            crop = band[y : y + HEIGHT, 2 : 2 + WIDTH]
            if (crop > 180).sum() < 80:
                continue
            last = y
            yield col + 1, y, crop


def read_text(cells, engine):
    """Batch whole rows vertically. Keep both lines of a wrapped name together."""
    if not cells:
        return []
    # At 3x, the extra margin separates two rows from two lines of the same row.
    band = np.vstack(
        [
            np.pad(
                255
                - np.clip((c.astype(np.float32) - 126) * 2.65, 0, 255).astype("uint8"),
                ((9, 10), (12, 12)),
                constant_values=255,
            )
            for c in cells
        ]
    )
    scale = 3
    data = cv2.imencode(
        ".png",
        cv2.resize(band, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC),
    )[1]
    proc = subprocess.run(
        [engine, "stdin", "stdout", "-l", "eng", "--psm", "6", "tsv"],
        input=data.tobytes(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=25,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=dict(os.environ, OMP_THREAD_LIMIT="1"),
    )
    outputs = [[] for _ in cells]
    for row in csv.DictReader(
        io.StringIO(proc.stdout.decode("utf-8")), delimiter="\t", quoting=csv.QUOTE_NONE
    ):
        if row["level"] != "5":
            continue
        index = (int(row["top"]) + int(row["height"]) // 2) // ((HEIGHT + 19) * scale)
        if 0 <= index < len(cells):
            outputs[index].append(row["text"])
    return [" ".join(tokens) for tokens in outputs]


def review(folder, names, engine):
    """Exact text matches are leads only. Always inspect the page and validation crop."""
    found = defaultdict(list)
    for f in sorted(folder.glob("*.png")):
        tag = PAGE.fullmatch(f.name)
        if not tag:
            continue
        try:
            with Image.open(f) as page:
                if page.mode != "L" or page.size != (708, 988):
                    raise ValueError("Wrong image dimensions")
                rows = list(cells(np.asarray(page)))
        except (ValueError, OSError):
            print("Skipped unreadable reference", f.name)
            continue
        for i in range(0, len(rows), 12):
            batch = rows[i : i + 12]
            labels = read_text([x[2] for x in batch], engine)
            for (col, y, crop), name in zip(batch, labels):
                if name in names:
                    found[name].append((tag[1], f.name, col, y, lettering(crop)))
    return found


def corroborated(rows):
    # Never count two frames of the same page as both sides.
    for side, _, _, _, a in rows:
        if side == "want":
            for other, _, _, _, b in rows:
                if other == "have" and next(matches(np.pad(b, 2), a), None) is not None:
                    return True
    return False


def main():
    from ascan_settings import PROFILE
    from order_cards.archive import capture_folder

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--folder", type=Path, default=capture_folder(PROFILE) / "selector-review"
    )
    parser.add_argument(
        "--pages", action="store_true", help="List saved pages without running OCR"
    )
    args = parser.parse_args()
    pages = [p for p in args.folder.glob("*.png") if PAGE.fullmatch(p.name)]
    print(f"{len(pages)} reference pages in {args.folder}")
    if args.pages or not pages:
        for p in sorted(pages):
            print(p.name)
        return
    config = json.loads((ROOT / "game_config.json").read_text(encoding="utf-8"))
    fees = json.loads((ROOT / "currency_gold_lookup.json").read_text(encoding="utf-8"))
    catalog = json.loads((ROOT / "currency_extras.json").read_text(encoding="utf-8"))
    family = set(catalog["Essences"]) | {
        n for n in catalog["Delirium"] if "Liquid " in n
    }
    names = {n for n in family if fees.get(n, 0) > 0}
    missing = names - set(config["currency_name_templates"])
    results = review(args.folder, names, config["tesseract_path"])
    print("Exact OCR suggestions only. Verify every full label visually.")
    for name in sorted(results.keys() & missing):
        rows = results[name]
        confidence = "both sides agree" if corroborated(rows) else "needs another view"
        print(name, confidence)
        for _, file, col, y, _ in rows:
            print(f"  {file}   column {col}   y {y}")
    count = sum(corroborated(results[name]) for name in results.keys() & missing)
    print(
        f"{len(results.keys() & missing)} of {len(missing)} missing names suggested, {count} agree on both sides"
    )
    print("Unseen or unreadable", ", ".join(sorted(missing - results.keys())) or "none")


if __name__ == "__main__":
    main()
