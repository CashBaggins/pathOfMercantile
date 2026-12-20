"""Read-only discrepancy study. Default uses only pre-existing forecast vintages."""
import argparse
import csv
import io
import math
import statistics
from collections import defaultdict
from contextlib import redirect_stdout
from datetime import datetime
from functools import lru_cache
from itertools import combinations, groupby

import pandas as pd

import arbitrage_opportunity as engine
from ascan_settings import PROFILE, ROOT, get_settings, read_json, verify_league
from market_signals import HUBS, gaps, metrics, project
from market_store import HOUR, load, series, stamp

NAMES = dict(zip(HUBS, ("Divine Orb", "Exalted Orb", "Chaos Orb")))
DIV = NAMES[HUBS[0]]


def vintage(folder, before):
    """Skip late backfills, including the current digest if it arrived during a scan."""
    end = int(before) // HOUR * HOUR
    for slot in (end, end - HOUR):
        file = folder / "forecasts" / f"{slot}.json.gz"
        if file.exists():
            board = load(file)
            if datetime.fromisoformat(board["seen"]).timestamp() < before:
                return board
    return None


@lru_cache(maxsize=72)
def hour_gaps(path):
    return dict(gaps(project(load(path)["pairs"])))


def reconstruct(folder, end, labels):
    # Historic publication latency is unknown. Never save this as a forecast.
    try:
        points = [hour_gaps(folder / "hours" / f"{t}.json.gz") for t in range(end - 24 * HOUR, end, HOUR)]
    except FileNotFoundError:
        return None
    rows = []
    for key in set().union(*points):
        x, a, b = key
        result = metrics([p.get(key) for p in points])
        if result:
            rows.append(dict(item=x, name=labels.get(x), a=a, b=b, **result))
    return dict(slot=end, seen=None, rows=rows)


def evaluate(order, graph, books, wallet, fees, rates, limits=(1, 50000)):
    """Highest modeled efficiency for this direction using only held units.

    Use fixed exposure ceilings for comparability with the early tests. Do
    not simulate asset liquidation, recommend orders or claim historical fills.
    """
    best = dict(gain=0., gold=0, efficiency=0.)
    for i, start in enumerate(order):
        rotation = order[i:] + order[:i]
        edges = [graph[x][y] for x, y in zip(rotation, rotation[1:] + rotation[:1])]
        stock = int(wallet.get(start) or 0)
        # Same sizing grid as the engine for large stacks, exhaustive up to 100.
        for _, amount in engine.sizes(min(stock, limits[0]) if start == DIV else stock, 0):
            if amount <= 0:
                continue
            orders = []
            result, gold, _ = engine.simulate_path(edges, books, amount, fees, orders=orders)
            if len(orders) != 3 or not 0 < gold <= limits[1] or result[start] < amount:
                continue
            gain = math.fsum((n - (amount if c == start else 0)) * rates[c] for c, n in result.items())
            efficiency = gain * 1e6 / gold
            if efficiency > best["efficiency"]:
                best.update(gain=gain, gold=gold, efficiency=efficiency)
    return best


def compare(frame, wallet, board, fees, limits=(1, 50000)):
    graph, books, names = engine.build_market_and_graph(frame)
    with redirect_stdout(io.StringIO()):
        rates = engine.build_robust_benchmark_rates(books, names, DIV)
    for row in board["rows"]:
        x, a, b = row["name"], NAMES[row["a"]], NAMES[row["b"]]
        if len({x, a, b}) != 3:
            continue
        if not all(c in fees and rates.get(c) for c in (x, a, b)):
            continue
        if not all(j in graph.get(i, {}) and i in graph.get(j, {}) for i, j in combinations([x, a, b], 2)):
            continue
        # Even a weak score has a sign. Include zero-priority controls.
        order = [b, x, a] if row["gap24"] > 0 else [a, x, b]
        direct = evaluate(order, graph, books, wallet, fees, rates, limits)
        reverse = evaluate(order[::-1], graph, books, wallet, fees, rates, limits)
        raw = -math.fsum(graph[i][j]["weight"] for i, j in zip(order, order[1:] + order[:1]))
        yield dict(item=x, anchors=a[0]+b[0], direction=" > ".join(order),
                   flow=row["flow"], priority=row["priority"], gap=row["gap24"],
                   top_log=raw, friction=abs(row["gap24"]) - raw, **direct,
                   opposite_gain=reverse["gain"])


def observations(profile, share, folder, *, retrospective=False, limits=(1, 50000), fixed_wallet=None):
    fees = read_json(ROOT / "currency_gold_lookup.json")
    labels = read_json(folder / "catalog.json") if retrospective else {}
    frame = pd.read_csv(share / "market_data.csv")
    with (profile / "live" / "wealth_log.csv").open(encoding="utf-8-sig") as stream:
        wallets = {int(r["ScanID"]): r for r in csv.DictReader(stream) if r["Event"] == "Scan"}
    refresh = {entry["scan_id"] for f in (profile / "live" / "plans").glob("*.json")
               if (entry := read_json(f)).get("request", {}).get("mode") == "refresh"}
    for scan, sample in frame.groupby("scan_id"):
        if scan not in wallets:
            continue
        wallet = wallets[scan]
        first = pd.to_datetime(sample.timestamp_utc, utc=True).min().timestamp()
        result = datetime.fromisoformat(wallet["Timestamp"]).timestamp()
        if not 0 <= result - first <= 120:
            continue  # exclude delayed/recovered data
        cutoff = first - 60  # buffer for navigation before first recorded book
        end = int(cutoff) // HOUR * HOUR
        if retrospective:
            board = reconstruct(folder, end, labels)
        else:
            board = vintage(folder, cutoff)
        if not board:
            continue
        pairs = set(zip(sample.currency_have, sample.currency_want))
        clean, _ = engine.validated_books(sample, pairs)
        for entry in compare(clean, wallet if fixed_wallet is None else fixed_wallet, board, fees, limits):
            yield dict(scan=scan, hour=stamp(board["slot"]), published=board["seen"],
                       refresh=scan in refresh, **entry)


def windows(rows):
    """First eligible appearance of each triangle per digest. Group choices by scan."""
    seen = set()
    for row in rows:
        key = row["hour"], row["item"], row["anchors"]
        if not row["refresh"] and key not in seen:
            seen.add(key)
            yield row


def selection(sample):
    """Compare one choice per hour. Estimate friction only from earlier hours."""
    history = defaultdict(list)
    for hour, items in groupby(sorted(sample, key=lambda r: r["hour"]), key=lambda r: r["hour"]):
        batch = list(items)
        for row in batch:
            prior = history[row["direction"]]
            row["adjusted"] = abs(row["gap"]) - statistics.median(prior) if prior else 0.
        for scan, entries in groupby(batch, key=lambda r: r["scan"]):
            choices = list(entries)
            if len(choices) > 1:
                picks = {field: max(choices, key=lambda r: (r[field], r["flow"], r["item"], r["anchors"]))
                         for field in ("flow", "priority", "adjusted")}
                control = next((r for r in choices if r["item"] == "Orb of Alchemy" and r["anchors"] == "EC"), None)
                if control:
                    picks["Alchemy EC"] = control
                yield hour, scan, picks
                break
        for row in batch:
            history[row["direction"]].append(row["friction"])


def report(rows):
    sample = list(windows(rows))
    print(f"{len(sample)} triangle windows across {len(set(r['hour'] for r in sample))} hours")
    print("Aligned top level positive", sum(r["top_log"] > 1e-10 for r in sample),
          "| Whole-unit surplus", sum(r["gain"] > 0 for r in sample),
          "| Opposite direction only", sum(r["opposite_gain"] > 0 and not r["gain"] for r in sample))
    results = list(selection(sample))
    print("First choice on", len(results), "multi-triangle hours")
    for field in ("flow", "priority", "adjusted", "Alchemy EC"):
        winners = [picks[field] for _, _, picks in results if field in picks]
        if winners:
            gold = sum(r["gold"] for r in winners)
            print(field, "positive", sum(r["gain"] > 0 for r in winners), "of", len(winners),
                  "| median D/M gold", round(statistics.median(r["efficiency"] for r in winners), 3),
                  "| modeled D", round(sum(r["gain"] for r in winners), 4), "| gold", int(gold))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retrospective", action="store_true", help="Reconstruct features from historical downloads")
    args = parser.parse_args()
    settings = get_settings()
    verify_league(PROFILE, settings.league_share)
    folder = series(settings.archive_share / "automation" / "markets", read_json(PROFILE / "league.json"))
    print("Retrospective only" if args.retrospective else "Only dated forecasts available before capture")
    report(list(observations(PROFILE, settings.league_share, folder, retrospective=args.retrospective)))
