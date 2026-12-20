"""Audit the wallet against its artwork, exchange fees and optional live catalogs.

Read-only. Never fetch data in the capture loop or change the trading checklist.
"""
import argparse
from html import unescape
import re

import numpy as np
import requests

from ascan_settings import PROFILE, ROOT, WALLET_CATEGORIES, read_json
from currency_tab import EXTRAS, FIXED, SAMPLE_ICONS, TIER_SLOTS, Reader
from market_reference import API, overview_rates
from stack_marks import LIMITS


def exchange_fees(page):
    """Parse the English exchange's named fee rows, ignoring gem sections."""
    parts = re.split(r'<h5\b[^>]*>([^<]+)</h5>', page)
    fees = {}
    for group, body in zip(parts[1::2], parts[2::2]):
        if group in ("Uncut Gems", "Gems"):
            continue
        rows = re.findall(r'<div class="flex-grow-1[^"]*">\s*<a\b[^>]*>([^<]+)</a>'
                          r'\s*<span>([\d,]+)</span>', body)
        for name, fee in rows:
            fees[unescape(name)] = int(fee.replace(",", ""))
    if not fees:
        raise ValueError("No exchange rows found. Check the upstream markup.")
    return fees


def audit(exchange=None, quotes=None):
    extras = read_json(ROOT / "currency_extras.json")
    fees = read_json(ROOT / "currency_gold_lookup.json")
    exceptions = read_json(ROOT / "currency_catalog_exceptions.json")
    shared = exceptions["shared_art"]
    outside = set(exceptions["outside_grid"])
    variants = [name for names in shared.values() for name in names]
    known = set(LIMITS)
    prices = {name: group for group, items in extras.items() for name in items}
    declared = set(prices) | set(SAMPLE_ICONS) | set(TIER_SLOTS)
    reader = Reader()
    errors = []

    def check(message, names):
        if names:
            errors.append(message + " — " + ", ".join(sorted(names)))

    check("Unknown price sources", set(extras) - set(WALLET_CATEGORIES) - {"Unquoted"})
    check("Catalog and reader differ", declared ^ known)
    with np.load(EXTRAS, allow_pickle=False) as art:
        check("Extra artwork and catalog differ", prices.keys() ^ set(art.files))
    check("Dedicated slots missing", set(FIXED) - known)
    check("Invalid bag limits", {k for k, v in LIMITS.items() if type(v) is not int or v < 1})
    check("Shared artwork must stay unpriced", shared.keys() - extras["Unquoted"].keys())
    check("Conflicting exceptions", ((known | outside) & set(variants)) | (known & outside))
    if (len(declared) != sum(map(len, extras.values())) + len(SAMPLE_ICONS) + len(TIER_SLOTS)
            or len(variants) != len(set(variants)) or len(reader.tracked) != len(known)):
        errors.append("Duplicate catalog labels or variants")
    check("Missing fees", (known - extras["Unquoted"].keys() | set(variants) | outside) - fees.keys())
    covered = known - shared.keys() | set(variants) | outside
    check("Fees without a coverage decision", fees.keys() - covered)
    if exchange is not None:
        check("New exchange items", exchange.keys() - covered)
        check("Changed or absent fees", {k for k, v in exchange.items() if fees.get(k) != v})
        check("Missing from exchange page", fees.keys() - exchange.keys() - {"Petition Splinter"})
    if quotes is not None:
        check("New price feed items", quotes.keys() - covered)
        check("Review price sources", {k for k, group in quotes.items()
                                       if k in prices and prices[k] != group})
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--online", action="store_true", help="also compare PoE2DB and league price feeds")
    args = parser.parse_args()
    fees = sources = None
    if args.online:
        league = read_json(PROFILE / "league.json")["league"]
        with requests.Session() as session:
            page = session.get("https://poe2db.tw/us/Currency_Exchange", timeout=20)
            page.raise_for_status()
            fees = exchange_fees(page.content.decode("utf-8"))
            sources, rates = {}, {}
            for group in WALLET_CATEGORIES:
                response = session.get(API, params={"league": league, "type": group}, timeout=20)
                response.raise_for_status()
                data = response.json()
                rates.update(overview_rates(data, group))
                sources.update({item["name"]: group for item in data["items"]})
        print(f"{len(fees)} non-gem exchange names, {len(LIMITS.keys() & rates.keys())} wallet quotes")
    errors = audit(fees, sources)
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Catalog OK | {len(LIMITS)} labels | {len(WALLET_CATEGORIES)} price categories")


if __name__ == "__main__":
    main()
