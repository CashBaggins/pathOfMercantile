"""Offline coverage audit, independent of pricing, tab routing and wallet policy.

python flex_catalog.py --reference reference.json --observations reviewed.csv

CSV input is *independently identified* placements (item,surface,slot), with
one-based linear slots, left to right then top to bottom. Use "bag" or "flex".
Use two empty position fields for a watchlist entry with no observed placement.
Print the matrix as CSV. No lookups, image collection or catalog updates.
"""
import argparse
import csv
import json
from pathlib import Path
import sys

import bag_units
from currency_tab import BAG, FLEX, FIXED, TIER_SLOTS, Reader
from stack_marks import LIMITS, TIERS
from stash_coverage import dedicated_page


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
    names = labels.union(exchange, quotes, observed, variants, outside)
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
        yield dict(item=name, coverage=status, exclusion=outside.get(name, ""),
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
    args = p.parse_args()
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
