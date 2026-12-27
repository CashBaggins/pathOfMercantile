"""Offline coverage audit, independent of pricing, tab routing and wallet policy.

python flex_catalog.py --reference reference.json --observations reviewed.csv

CSV input is *independently identified* placements (item,surface,slot), with
one-based linear slots, left to right then top to bottom. Use "bag" or "flex".
Use two empty position fields for a watchlist entry with no observed placement.
Print the matrix as CSV. No lookups, image collection or catalog updates.

Alternatively, --review-crops FOLDER --art FOLDER compares saved native
diagnostics with pinned public sprites for missing names. The strongest
resemblance is a review lead only, including when the reference wins.
"""
import argparse
import csv
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys

import cv2
import numpy as np
from PIL import Image

import bag_units
from currency_tab import BAG, FLEX, FIXED, TIER_SLOTS, Reader, _sprite
from stack_marks import LIMITS, TIERS
from stash_coverage import dedicated_page


REVIEW = json.loads(Path(__file__).with_name("flex_review_art.json").read_bytes())


def review_art(directory):
    """Build only detached comparison patches. Never insert into the reader."""
    result = {}
    for name, ref in REVIEW.items():
        path = directory / ref["url"].rsplit("/", 1)[-1]
        data = path.read_bytes()
        if name in LIMITS or sha256(data).hexdigest() != ref["sha256"]:
            raise ValueError(f"Review registry needs updating for {name}")
        with Image.open(BytesIO(data)) as im:
            result[name] = _sprite(np.asarray(im.convert("RGBA")))[26:61, 9:62]
    return result


def review_crops(reader, paths, patches):
    from currency_validation import _load

    for path in paths:
        _, meta, tile = _load(path)
        pos = tuple(meta["origin"])
        source = meta["source"]
        if not ((source == "bag" and pos in BAG) or (source == "tab" and pos in FLEX)):
            continue
        item, count, issue, score = reader.read_slot(tile, pos, None, bag=source == "bag")
        # Include old positives as possible collisions. No threshold, no
        # candidate exclusion, and no quantity attached to a proposed name.
        region = tile[20:67, 2:67]
        scores = sorted(((float(cv2.matchTemplate(region, patch, cv2.TM_CCOEFF_NORMED).max()), name)
                         for name, patch in patches.items()), reverse=True)
        yield dict(file=path.name, rgb_sha256=sha256(tile.tobytes()).hexdigest(),
                   source=source, x=pos[0], y=pos[1], reader_item=item, reader_count=count,
                   reader_issue=issue, reader_fit=score, nearest_art_only=scores[0][1],
                   resemblance=scores[0][0], next_art=scores[1][1], next_resemblance=scores[1][0])


def placements(rows):
    result = {}
    for row in rows:
        item, surface, number = (row[field].strip() for field in ("item", "surface", "slot"))
        if not item:
            raise ValueError("Missing item")
        slots = result.setdefault(item, {"flex": set(), "bag": set()})
        if not surface and not number:
            continue
        if surface not in slots or not 1 <= int(number) <= len(FLEX if surface == "flex" else BAG):
            raise ValueError(f"Invalid observation for {item}: {surface} {number}")
        slots[surface].add(int(number))
    return result


def matrix(reader, exceptions, exchange, quotes, observed):
    """Account separately for reviewed placements, coverage decisions and actual art."""
    shared = exceptions["shared_art"]
    variants = {variant: group for group, names in shared.items() for variant in names}
    outside = exceptions["outside_grid"]
    aliases = bag_units.references()[1]
    labels = set(reader.tracked)
    names = labels.union(exchange, quotes, observed, variants, outside, REVIEW)
    for name in sorted(names):
        label = variants.get(name, name)
        base, tier = TIERS.get(label, (label, 1))
        slots = observed.get(name, {})
        has_art = label in labels and base in reader.icons
        if name in outside:
            status = "recheck exclusion" if any(slots.values()) or has_art else "excluded"
        elif not has_art:
            status = "missing"
        elif name in variants or name in shared:
            status = "shared"
        else:
            status = "template"
        yield dict(item=name, coverage=status, exclusion=outside.get(name, ""), review_only=name in REVIEW,
                   reader_label=label if has_art else "", bag_limit=LIMITS.get(label, ""),
                   wallet_route=dedicated_page(label) or "",
                   quest_collision=label in aliases, fixed=name in FIXED or name in TIER_SLOTS,
                   badge=tier if tier > 1 else "", fee_list=name in exchange, quoted=name in quotes,
                   **{f"{surface}_observed": " ".join(map(str, sorted(slots.get(surface, ()))))
                      for surface in ("flex", "bag")})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reference", type=Path, help="saved reference with divine_per_unit")
    p.add_argument("--observations", type=Path, help="reviewed placements or watchlist CSV")
    p.add_argument("--fees", type=Path, default=Path(__file__).with_name("currency_gold_lookup.json"),
                   help="optional snapshot of name to fee, never used for recognition")
    p.add_argument("--review-crops", type=Path, help="private copy of native diagnostic PNGs")
    p.add_argument("--art", type=Path, help="local public sprites listed in flex_review_art.json")
    args = p.parse_args()
    if args.review_crops or args.art:
        if not args.art or not args.review_crops or not args.review_crops.is_dir():
            p.error("Provide both a crop directory and --art")
        results = review_crops(Reader(), sorted(args.review_crops.glob("*.png")), review_art(args.art))
        w = None
        for row in results:
            if w is None:
                w = csv.DictWriter(sys.stdout, fieldnames=row.keys(), lineterminator="\n")
                w.writeheader()
            w.writerow(row)
        if w is None:
            p.error("No bag or free Currency cells in this folder")
        return
    exceptions = json.loads(Path(__file__).with_name("currency_catalog_exceptions.json").read_bytes())
    quotes = json.loads(args.reference.read_bytes())["divine_per_unit"] if args.reference else {}
    observed = {}
    if args.observations:
        with args.observations.open(encoding="utf-8-sig", newline="") as f:
            observed = placements(csv.DictReader(f))
    rows = list(matrix(Reader(), exceptions, json.loads(args.fees.read_bytes()), quotes, observed))
    w = csv.DictWriter(sys.stdout, fieldnames=rows[0].keys(), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)


if __name__ == "__main__":
    main()
