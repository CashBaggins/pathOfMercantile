import pandas as pd
import wealth
import scan_protocol as protocol
import scan_planner
import discovery_coverage as coverage
import trade_gold
import portfolio
from sizing_progress import SizingProgress
import execution_options
import execution_planning
import stash_coverage
import trade_log
from ascan_settings import get_settings, read_json, verify_league, expected_pairs, matches_run
import math
from fractions import Fraction
from itertools import permutations
import collections
import sys
import json
import time
import csv # Import csv for logging
from pathlib import Path
from datetime import datetime, timezone # For timestamping alerts

# --- Configuration Files ---
SETTINGS = get_settings()
SHARED = SETTINGS.active_share
PROFILE = SETTINGS.profile or Path(".")
LOG_DIR = SETTINGS.log_dir
DATA_FILE = SHARED / "market_data.csv"
OCR_COMPLETE_FILE = SHARED / "ocr_complete.json"
ARBITRAGE_ALERT_FILE = SHARED / "arbitrage_alert.json"
MY_CURRENCY_FILE = PROFILE / 'my_currency.json'
LAST_PROCESSED_FILE = LOG_DIR / 'last_processed.json'
CURRENCY_GOLD_LOOKUP_FILE = Path('currency_gold_lookup.json')

# --- [ NEW LOGGING FILES ] ---
# New log for the best opportunity found in each scan
OPPORTUNITY_LOG_FILE = LOG_DIR / 'opportunity_log.csv'
# New log for the calculated VWAP benchmark rates for each scan
ROBUST_RATES_LOG_FILE = LOG_DIR / 'robust_rates_log.csv'

BENCHMARK_CURRENCY = "Divine Orb"
POLL_INTERVAL_SECONDS = 3 # How often to check for the flag file
_arrivals = coverage.Arrivals()
_sizing_progress = SizingProgress()
# Define the investment fractions to test for optimal sizing
# 1.0 = 100% of calculated capital
# INVESTMENT_SCALES = [0.2, 0.4, 0.6, 0.8, 1.0] 
INVESTMENT_SCALES = [0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]

# --- [ NEW HELPER FUNCTION ] ---
def append_to_csv(filepath, header, data_row):
    """Appends a row to a CSV file, creating it with header if needed."""
    file_exists = filepath.exists()
    try:
        with open(filepath, 'a', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            if not file_exists or filepath.stat().st_size == 0:
                writer.writerow(header)
            writer.writerow(data_row)
        return True
    except IOError as e:
        print(f"CRITICAL ERROR: Could not write to {filepath}: {e}")
        return False

# --- State Management Functions (Unchanged) ---

def get_last_processed_scan():
    """Reads the last scan ID we successfully processed."""
    try:
        with open(LAST_PROCESSED_FILE, 'r') as f:
            return json.load(f).get('last_processed_id', -1)
    except (FileNotFoundError, json.JSONDecodeError):
        return -1

def set_last_processed_scan(scan_id):
    """Writes the new last processed scan ID to our state file."""
    try:
        protocol.write(LAST_PROCESSED_FILE, {'last_processed_id': scan_id})
    except IOError as e:
        print(f"CRITICAL ERROR: Could not write to {LAST_PROCESSED_FILE}: {e}")
        return False
    return True


def _retire_scan(number, state):
    # A wake means the cursor has advanced, including recovery of an alert
    # published just before a failed cursor write. The child still verifies
    # the exact archive receipt, OCR service and immutable selected terms.
    if set_last_processed_scan(number) and state.get("handoff"):
        import early_check
        early_check.notify(state)


def get_latest_complete_scan():
    """Reads the OCR_COMPLETE_FILE to see the latest finished scan."""
    try:
        with open(OCR_COMPLETE_FILE, 'r') as f:
            content = f.read()
            if not content:
                print(f"Warning: {OCR_COMPLETE_FILE} is empty, treating as no new scan.")
                return -1
            return json.loads(content).get('latest_complete_scan', -1)
    except FileNotFoundError:
        return -1
    except json.JSONDecodeError:
         print(f"Warning: Error decoding JSON from {OCR_COMPLETE_FILE}. Retrying.")
         return -1
    except IOError as e:
        print(f"File read error on {OCR_COMPLETE_FILE}, retrying... ({e})")
        return -1
    except Exception as e:
        print(f"Unexpected error reading {OCR_COMPLETE_FILE}: {e}")
        return -1

# --- Data Loading and Rate Building (Unchanged) ---

def load_gold_costs(filepath):
    """Loads the currency-to-gold-cost lookup file."""
    try:
        with open(filepath, 'r') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        print(f"WARNING: Could not load {filepath}. Gold costs will be 0. Error: {e}")
        return {}

def build_robust_benchmark_rates(market_books, currencies, benchmark_currency):
    """
    Builds a robust, depth-weighted numéraire rate table using the
    competing quotes in rows 1-5, weighted by offered benchmark units.
    """
    print(f" [INFO] Building robust benchmark rate table relative to: {benchmark_currency}")
    rates = {c: 0.0 for c in currencies}
    if benchmark_currency not in market_books:
        print(f" [CRITICAL] Benchmark currency '{benchmark_currency}' not found in market. Cannot rank.")
        return rates
        
    rates[benchmark_currency] = 1.0

    for curr in currencies:
        if curr == benchmark_currency:
            continue
        
        try:
            book = market_books[benchmark_currency][curr]['competing_trades']
            if not book:
                continue
        except KeyError:
            continue

        total_stock = 0.0
        total_value = 0.0
        
        for ratio, stock in book:
            if ratio <= 0:
                continue
            value_in_benchmark = 1.0 / ratio
            total_stock += stock
            total_value += stock * value_in_benchmark

        if total_stock > 0:
            robust_rate = total_value / total_stock
            rates[curr] = robust_rate

    unvalued = [c for c, r in rates.items() if r == 0.0 and c != benchmark_currency]
    if unvalued:
        print(f" [WARN] Could not find robust conversion for: {', '.join(unvalued)}")
        
    return rates

def load_and_filter_data(filepath, scan_id):
    """Loads and filters data for the specified scan_id."""
    try:
        full_df = pd.read_csv(filepath)
    except FileNotFoundError:
        print(f" [ERROR] Data file not found at {filepath}", file=sys.stderr)
        return None
    except pd.errors.EmptyDataError:
        print(f" [WARN] Data file {filepath} is empty.", file=sys.stderr)
        return None
    except Exception as e:
        print(f" [ERROR] Error loading data: {e}", file=sys.stderr)
        return None

    if full_df.empty:
        print(" [ERROR] Data file is empty.")
        return None

    df = full_df[full_df['scan_id'] == scan_id].copy()

    if df.empty:
        print(f" [INFO] No data found for scan_id {scan_id} in {filepath}")
        return None

    return df

def build_market_and_graph(df):
    """Builds market books and L1 graph from filtered dataframe."""
    market_books = collections.defaultdict(lambda: collections.defaultdict(dict))
    graph = collections.defaultdict(dict)
    all_currencies = set(df['currency_have']) | set(df['currency_want'])
    grouped = df.groupby(['currency_have', 'currency_want'])

    for (have_curr, want_curr), group in grouped:
        
        known_rows = group[group['row_num'] <= 5]
        
        available = known_rows[known_rows['trade_type'] == 'available_trades'].sort_values('ratio', ascending=False)
        competing = known_rows[known_rows['trade_type'] == 'competing_trades'].sort_values('ratio', ascending=True)

        market_books[have_curr][want_curr]['available_trades'] = [(row['ratio'], row['stock']) for _, row in available.iterrows()]
        market_books[have_curr][want_curr]['competing_trades'] = [(row['ratio'], row['stock']) for _, row in competing.iterrows()]

        if not available.empty:
            best_ask = available.iloc[0]
            if best_ask['ratio'] > 0:
                weight = -math.log(best_ask['ratio'])
                graph[have_curr][want_curr] = {'weight': weight, 'type': 'buy', 'have': have_curr, 'want': want_curr}

        if not competing.empty:
            best_bid = competing.iloc[0]
            if best_bid['ratio'] > 0:
                weight = math.log(best_bid['ratio'])
                graph[want_curr][have_curr] = {'weight': weight, 'type': 'sell', 'have': want_curr, 'want': have_curr}

    return graph, market_books, list(all_currencies)

# --- Core Arbitrage Logic (Bellman-Ford Unchanged) ---

def find_candidate_paths_with_bellman_ford(graph, currencies, start_node):
    """Stage 1: The Finder."""
    distance = {node: float('inf') for node in currencies}
    predecessor = {node: None for node in currencies}
    predecessor_edge_data = {node: None for node in currencies}
    distance[start_node] = 0

    for _ in range(len(currencies) - 1):
        for u in graph:
            for v, data in graph[u].items():
                if distance[u] == float('inf'): continue
                if distance[u] + data['weight'] < distance[v]:
                    distance[v] = distance[u] + data['weight']
                    predecessor[v] = u
                    predecessor_edge_data[v] = data

    negative_cycles = []
    seen_cycles = set()

    for u in graph:
        for v, data in graph[u].items():
            if distance[u] == float('inf'): continue
            if distance[u] + data['weight'] < distance[v]:
                cycle_node = v
                for _ in range(len(currencies)):
                    if cycle_node not in predecessor or predecessor[cycle_node] is None:
                        cycle_node = None; break
                    cycle_node = predecessor[cycle_node]
                if cycle_node is None: continue

                cycle = []
                curr = cycle_node
                while True:
                    if curr not in predecessor_edge_data or predecessor_edge_data[curr] is None: break
                    edge_data = predecessor_edge_data[curr]
                    cycle.append(edge_data)
                    curr = predecessor[curr]
                    if curr == cycle_node: break
                    if not curr or curr not in predecessor: break
                if not cycle or curr != cycle_node: continue

                cycle.reverse()
                cycle_key = tuple(d['have'] + '→' + d['want'] for d in cycle)
                if cycle_key not in seen_cycles:
                    negative_cycles.append(cycle)
                    seen_cycles.add(cycle_key)
    return negative_cycles

SEARCH_VERSION = 2


def _short_paths(graph, currencies):
    """Walk actual neighbors only. Each starting balance needs its own rotation."""
    neighbors = {x: sorted(graph.get(x, {})) for x in currencies}
    paths = []

    def walk(nodes, steps):
        x, start = nodes[-1], nodes[0]
        if len(nodes) >= 3 and start in graph.get(x, {}):
            cycle = steps + [graph[x][start]]
            if math.fsum(edge["weight"] for edge in cycle) < -1e-12:
                paths.append(cycle)
        if len(nodes) < 4:
            for y in neighbors[x]:
                if y in neighbors and y not in nodes:
                    walk(nodes + [y], steps + [graph[x][y]])

    for x in sorted(neighbors):
        walk([x], [])
    return sorted(paths, key=len)


def candidate_paths(graph, currencies, *, portfolio_scan=False, search_version=SEARCH_VERSION):
    """Complete short-cycle coverage plus bounded longer cycles on large desk scans."""
    if portfolio_scan and search_version == SEARCH_VERSION:
        paths = _short_paths(graph, currencies)
        if len(currencies) > 6:
            paths.extend(p for p in _bounded_paths(graph, currencies)
                         if len(p) > 4 and math.fsum(e["weight"] for e in p) < -1e-12)
        return paths

    # Preserve the search boundary in earlier saved replays.
    if len(currencies) <= (6 if portfolio_scan else 5):
        paths = []
        for length in range(3, min(len(currencies), 4) + 1):
            for route in permutations(sorted(currencies), length):
                edges = [graph.get(a, {}).get(b) for a, b in zip(route, route[1:] + route[:1])]
                if all(edges) and math.fsum(e["weight"] for e in edges) < -1e-12:
                    paths.append(edges)
        return paths

    return _bounded_paths(graph, currencies)


def _bounded_paths(graph, currencies):
    source = "SUPER_SOURCE_NODE"
    augmented = collections.defaultdict(dict, graph)
    for node in currencies:
        augmented[source][node] = dict(weight=0, type="start", have=source, want=node)
    rotations = {}
    for cycle in find_candidate_paths_with_bellman_ford(augmented, currencies + [source], source):
        for i in range(len(cycle)):
            path = cycle[i:] + cycle[:i]
            rotations[tuple(edge["have"] for edge in path)] = path
    return list(rotations.values())


def sizes(stock, convert):
    """For small wallets the usual percentage steps can miss the only fillable size."""
    if not convert and 0 <= stock <= 100:
        return [(amount / stock, amount) for amount in range(1, stock + 1)]
    return [(scale, math.floor(stock * scale)) for scale in INVESTMENT_SCALES]


def funding_sizes(path, stock, divine_budget):
    """Try owned units independently. Never use a funding book twice on one route."""
    for scale, amount in sizes(stock, 0):
        if amount:
            yield scale, amount, 0
    start = path[0]['have']
    if not divine_budget or start == BENCHMARK_CURRENCY:
        return
    if any({edge['have'], edge['want']} == {BENCHMARK_CURRENCY, start} for edge in path):
        return
    for scale, amount in sizes(stock, divine_budget):
        funding = math.floor(divine_budget * scale)
        if funding:
            yield scale, amount, funding


# --- Simulation Functions ---

def simulate_buy_step(amount_to_spend_have, book):
    """
    Simulates a 'buy' step (available_trades).
    Returns: (total_bought_want, total_cost_have)
    """
    total_bought_want = 0
    total_cost_have = 0
    for ratio, stock_in_want in book:
        if ratio <= 0: continue
        # Recover simple fractions such as 1 : 2.6 after a CSV float round trip.
        ratio = Fraction(str(ratio)).limit_denominator(10**7)
        if not ratio:
            continue
        stock_in_want = int(stock_in_want)
        remaining_to_spend_have = amount_to_spend_have - total_cost_have
        if remaining_to_spend_have <= 0: break
        amount_we_can_buy_want = math.floor(remaining_to_spend_have * ratio)
        if amount_we_can_buy_want <= 0: break
        amount_to_buy_want = min(amount_we_can_buy_want, stock_in_want)
        cost_for_this_buy_have = math.ceil(amount_to_buy_want / ratio)
        if cost_for_this_buy_have > remaining_to_spend_have:
            amount_to_buy_want -= 1
            if amount_to_buy_want <= 0: break
            cost_for_this_buy_have = math.ceil(amount_to_buy_want / ratio)
            if cost_for_this_buy_have > remaining_to_spend_have: break
        total_bought_want += amount_to_buy_want
        total_cost_have += cost_for_this_buy_have
    return int(total_bought_want), int(total_cost_have)

def simulate_sell_step(amount_to_sell_want, book):
    """
    Simulates a 'sell' step (competing_trades).
    Returns: (total_proceeds_have, amount_sold_want)
    """
    # Competing orders offer HAVE. E.g. 270 Ex per Divine, stock 5,
    # means up to 5 Divines. Spend only what the whole units cost.
    reverse = ((1 / Fraction(str(ratio)), stock) for ratio, stock in book if ratio > 0)
    return simulate_buy_step(amount_to_sell_want, reverse)


def recover_principal(portfolio, start, held, divine_cost, books, fees, log, orders=None):
    """Return extra gold spent, or None when this loop leaves a funding deficit."""
    if portfolio.get(start, 0) < held:
        return None
    if not divine_cost:
        return 0
    missing = divine_cost - portfolio.get(BENCHMARK_CURRENCY, 0)
    if missing <= 0:
        return 0
    # Reserve all original holdings. Restore only the Divines actually spent,
    # using executable reverse depth and paying the extra exchange fee.
    spare = portfolio[start] - held
    book = books.get(BENCHMARK_CURRENCY, {}).get(start, {}).get('competing_trades', [])
    spent = 0
    needed = missing
    for price, stock in book:
        received, cost = simulate_sell_step(spare - spent, [(price, min(stock, needed))])
        if not received:
            break
        spent += cost
        needed -= received
        if not needed:
            break
    if needed or not fees.get(BENCHMARK_CURRENCY):
        return None
    fee = missing * fees[BENCHMARK_CURRENCY]
    portfolio[start] -= spent
    portfolio[BENCHMARK_CURRENCY] = divine_cost
    if orders is not None:
        orders.append(dict(give=start, take=BENCHMARK_CURRENCY, offered=spent,
                           requested=missing, fee=fee))
    log.append(f"  Restore funding: {spent:,} {start} → {missing:,} {BENCHMARK_CURRENCY} ({fee:,.0f}g)")
    return fee

# --- [ MAJOR REFACTOR: simulate_path ] ---
def simulate_path(path, market_books, initial_investment, gold_cost_lookup, 
                  pre_trade_gold_cost=0.0, pre_trade_log_line=None, orders=None):
    """
    Stage 2: The Portfolio Calculator.
    Simulates a path by tracking a full portfolio to account for
    intermediate "dust" currency.
    Returns: (final_portfolio, total_gold_cost, log)
    """
    if not path: 
        return collections.defaultdict(int), 0, ["Empty path provided."]
    
    start_currency = path[0]['have']
    
    # --- Portfolio Simulation ---
    portfolio = collections.defaultdict(int)
    portfolio[start_currency] = initial_investment
    
    total_gold_cost = pre_trade_gold_cost # Start with pre-trade cost
    log = []
    
    # Add pre-trade log line if it exists
    if pre_trade_log_line:
        log.append(pre_trade_log_line)
        
    path_str = ' → '.join(d['have'] for d in path) + ' → ' + path[0]['have']
    log.append(f"PATH | {path_str}")
    log.append(f"  Start Portfolio: {initial_investment:,} {start_currency}")

    for i, step in enumerate(path):
        currency_to_spend = step['have']
        currency_to_receive = step['want']
        
        # Get the *entire* amount of the currency we need to spend
        amount_to_spend = portfolio[currency_to_spend]
        
        if amount_to_spend <= 0:
            log.append(f"  Step {i+1} (FAIL): No {currency_to_spend} in portfolio to spend. Stopping.")
            break # Stop simulation if we have no currency for this step

        step_gold_cost = 0.0
        gold_per_unit = gold_cost_lookup.get(currency_to_receive, 0) or 0
        
        amount_received = 0
        amount_cost = 0

        if step['type'] == 'buy':
            try:
                book = market_books[currency_to_spend][currency_to_receive]['available_trades']
                if not book: raise KeyError
            except KeyError:
                log.append(f"  Step {i+1} (FAIL): No 'available_trades' (Ask) book for {currency_to_spend}→{currency_to_receive}")
                break
                
            amount_received, amount_cost = simulate_buy_step(amount_to_spend, book)
            step_gold_cost = gold_per_unit * amount_received
            log.append(f"  Step {i+1} (BUY): Spent {amount_cost:,} {currency_to_spend} → {amount_received:,} {currency_to_receive} ({step_gold_cost:,.0f}g)")
            
        elif step['type'] == 'sell':
            try:
                book = market_books[currency_to_receive][currency_to_spend]['competing_trades']
                if not book: raise KeyError
            except KeyError:
                log.append(f"  Step {i+1} (FAIL): No 'competing_trades' (Bid) book for {currency_to_receive}<-{currency_to_spend}")
                break
                
            amount_received, amount_cost = simulate_sell_step(amount_to_spend, book)
            step_gold_cost = gold_per_unit * amount_received
            log.append(f"  Step {i+1} (SELL): Sold {amount_cost:,} {currency_to_spend} → {amount_received:,} {currency_to_receive} ({step_gold_cost:,.0f}g)")

        if amount_received <= 0:
            break
        if orders is not None:
            orders.append(dict(give=currency_to_spend, take=currency_to_receive,
                               offered=amount_cost, requested=amount_received, fee=step_gold_cost))
        # --- Update Portfolio (The Core "Dust" Fix) ---
        portfolio[currency_to_spend] -= amount_cost     # Subtract what was spent
        portfolio[currency_to_receive] += amount_received # Add what was received
        # ---
        
        total_gold_cost += step_gold_cost

    else:
        # Only closed loops can be ranked. An unspent balance is not proof
        # that the final currency was bought back.
        log.append("  --- Final Portfolio ---")
        for currency, amount in portfolio.items():
            if amount > 0:
                log.append(f"  {currency}: {amount:,}")
        log.append("  -----------------------")
        return portfolio, total_gold_cost, log
    log.append("  Incomplete loop. No return to the starting currency.")
    return None, total_gold_cost, log
# --- [ END REFACTOR ] ---


def validated_books(df, pairs):
    """The OCR completion marker can also mean a timeout. Check the books themselves."""
    if df is None or df.empty:
        raise ValueError("No order book rows")
    rows = df[df.row_num.between(1, 5)].copy()
    keys = ["currency_have", "currency_want", "trade_type"]
    wanted = {(a, b, side) for a, b in pairs for side in ("available_trades", "competing_trades")}
    if set(rows[keys].itertuples(index=False, name=None)) != wanted:
        raise ValueError("Missing or unexpected pair or book side")
    if rows.duplicated(keys + ["row_num"]).any() or not (rows.groupby(keys).row_num.min() == 1).all():
        raise ValueError("Duplicate depth or missing first row")
    for col in ("ratio", "stock"):
        rows[col] = pd.to_numeric(rows[col], errors="coerce")
        if not (rows[col].gt(0) & rows[col].lt(math.inf)).all():
            raise ValueError("Invalid price or stock")
    if rows.groupby(keys[:2]).lot_id.nunique().ne(1).any():
        raise ValueError("Conflicting captures for a pair")
    dates = pd.to_datetime(rows.timestamp_utc, utc=True, errors="coerce")
    if dates.isna().any() or dates.max() > datetime.now(timezone.utc):
        raise ValueError("Invalid capture timestamp")
    return rows, dates.min().isoformat()


def check_captures(rows, scan_id, shared, league, *, session=None, reader=None):
    """Gate alerts on the actual pixels, even when laptop OCR used a model."""
    from exchange_digits import DigitReader
    if reader is None:
        reader = DigitReader()
    for lot, group in rows.groupby("lot_id", dropna=False):
        prefix = f"scan_{scan_id:06d}_"
        if not isinstance(lot, str) or not lot.startswith(prefix) or not lot[len(prefix):].isdecimal():
            raise ValueError(f"Invalid capture id {lot}")
        location = shared / "completed"
        meta = read_json(location / f"{lot}.json")
        if (meta.get("scan_id") != scan_id or meta.get("league") != league or meta.get("lot_id") != lot
                or (session is not None and meta.get("session") != session)
                or any(not group[key].eq(meta.get(key)).all()
                       for key in ("currency_have", "currency_want", "timestamp_utc"))):
            raise ValueError(f"Capture metadata mismatch for {lot}")
        try:
            book = reader.read(location / f"{lot}.png")
        except ValueError as error:
            raise ValueError(f"Unconfirmed capture {lot}: {error}") from error
        if set(book) != {"available_trades", "competing_trades"} or not all(book.values()):
            raise ValueError(f"Incomplete capture for {lot}")
        counts = [len(book[k]) for k in ("available_trades", "competing_trades")]
        if meta.get("status") == "no_depth" or meta.get("visible_levels", counts) != counts:
            raise ValueError(f"Visible levels disagree for capture {lot}")
        for side, levels in book.items():
            shown = group[group.trade_type == side].sort_values("row_num")
            if list(shown.row_num) != list(range(1, len(levels)+1)):
                raise ValueError(f"Incomplete {side} for {lot}")
            for row, (ratio, stock) in zip(shown.itertuples(), levels):
                if row.stock != stock or not math.isclose(row.ratio, ratio, rel_tol=1e-12):
                    raise ValueError(f"Capture mismatch for {lot} {side} row {row.row_num}")


def publish_alert(record):
    protocol.mark("publishing")
    protocol.write(ARBITRAGE_ALERT_FILE, record)
    protocol.mark("alert_published")
    if SETTINGS.profile and (record.get("plan") or {}).get("preview_ref"):
        import early_check
        early_check.outcome(PROFILE, record)
    if record.get("plan"):
        # Desktop evidence only. A subsequent capture replaces the shared alert.
        try:
            saved = scan_planner.path(PROFILE, record["session"], record["scan_id"])
            protocol.write(saved.with_suffix(".result.json"), record)
        except OSError as error:
            print(f" [WARN] Could not save scan comparison: {error}")


def reject_scan(scan_id, reason):
    if SETTINGS.profile and scan_planner.planned(SETTINGS.session):
        try:
            plan = scan_planner.snapshot(PROFILE, SETTINGS.session, scan_id)
            if plan.get("preview_ref"):
                import early_check
                early_check.outcome(PROFILE, dict(session=SETTINGS.session, scan_id=scan_id,
                                    plan=plan, problem=str(reason), timestamp=early_check.now()))
        except (KeyError, TypeError, ValueError, OSError):
            pass
    print(f" [STOP] Scan {scan_id}: {reason}")
    publish_alert(dict(scan_id=scan_id, session=SETTINGS.session, timestamp=datetime.now(timezone.utc).isoformat(),
                       profitable=False, best_loop=None, problem=str(reason)))


def verify_live(state, checklist, league, oldest, request=None, evidence=None):
    if read_json(SHARED / "run_state.json") != state:
        raise ValueError("Scan superseded.")
    if scan_planner.resolve(PROFILE, SHARED, state) != (checklist, request):
        raise ValueError("Checklist changed during analysis. Run a new scan.")
    done = coverage.terminal(SHARED, state, checklist, league, request)
    if evidence and done != evidence["ocr"]:
        raise ValueError("OCR result changed during verification.")
    if oldest is None and evidence and not evidence["usable"]:
        return
    first = datetime.fromisoformat(oldest).timestamp()
    if not int(state["started"]) <= first <= time.time():
        raise ValueError("Capture time outside this scan.")
    if (request or {}).get("policy") != scan_planner.POLICY and time.time() >= first + protocol.QUOTE_TTL:
        raise ValueError("Quotes expired. Run a new scan.")


def portfolio_result(books, rates, fees, paths, inputs, progress=lambda *_: None, *, discovery_pool=None):
    """Run the same pure decision for a desktop scan and its offline replay."""
    request = inputs["request"]
    partial = coverage.partial(inputs)
    if partial:
        if not coverage.discovery(request):
            raise ValueError("Partial evidence is for discovery only")
        if request["pairs"] != [m["pair"] for m in inputs["coverage"]["markets"]]:
            raise ValueError("Original discovery coverage changed")
        usable = coverage.usable_pairs(inputs["coverage"])
        if usable != {(x, y) for x in books for y in books[x]}:
            raise ValueError("Unverified market supplied to discovery")
    eligible = stash_coverage.funding_counts(inputs["wallet"], inputs)
    cash = portfolio.available(eligible, inputs["pending"])
    # Preserve historical forecasts, including v1 advisory-only results.
    version = inputs.get("execution_model", 1)
    if version not in (1, execution_planning.VERSION):
        raise ValueError("Unsupported saved order construction version")
    posted = version == execution_planning.VERSION and request["mode"] != "consolidate"
    factory = execution_planning.PostedExchange if posted else portfolio.Exchange
    market = factory(books, rates, fees, cash, inputs["gold"]["balance"])
    if "option" in request and (not posted or request["mode"] != "refresh" or partial):
        raise ValueError("A selected alternative needs a full focused check.")
    if posted:
        execution_planning.validate(market, request, partial)
    if request["mode"] == "consolidate":
        sales = market.consolidation(request["source"], request["target"])
        winner, plan = scan_planner.decision(request, [])
        plan.update(sales=sales, source=request["source"], target=request["target"])
    else:
        current = inputs.get("search_version", SEARCH_VERSION) == SEARCH_VERSION
        selected = request.get("selected") if current and request["mode"] == "refresh" else None
        if selected:
            for x, y in scan_planner.dependencies(selected):
                if (x, y) not in market.depth or (y, x) not in market.depth:
                    raise ValueError(f"Missing refresh depth for {x} / {y}")
        ranked = market.search(paths, progress, selected=selected)
        if partial:
            ranked, withheld = coverage.independent(request, ranked, usable)
            market.stats["withheld"] = withheld
            if posted:
                independent, _ = coverage.independent(request, market.inventory_only.values(), usable)
                market.inventory_only = dict(enumerate(independent))
        if posted and discovery_pool is not None and scan_planner.discovery(request):
            discovery_pool.update(ranked=ranked, market=market)
        if "option" in request:
            import desk_choices
            exact, reason = desk_choices.check_exact(market, request)
            winner, plan = scan_planner.decision(request, [exact] if exact else ranked,
                                                 review_only=not exact)
            if reason:
                plan["option_change"] = reason
        else:
            winner, plan = scan_planner.decision(request, ranked, compare_sales=current)
    result = dict(policy=request["policy"], best_loop=winner, profitable=bool(winner),
                plan=plan, rates=rates, search=market.stats, gold_cap=market.gold,
                gold_read=inputs["gold"], over_budget=market.stats["over_budget"],
                reserved={k: n-cash.get(k, 0) for k,n in inputs["wallet"].items()
                          if cash.get(k, 0) < n})
    if posted:
        resize = None if winner else execution_planning.retain_resize(request, ranked, plan)
        assessment = execution_planning.assessment(books, market, ranked, plan, winner, paths,
                                                   partial=partial, resize=resize)
        result.update(execution_model=version, execution_assessment=assessment)
    if partial:
        # Only fully independent previews. Never authorize or publish orders.
        if winner is not None or plan.get("selected") or plan["mode"] != "discovery":
            raise ValueError("A partial discovery cannot authorize orders")
        result["coverage"] = inputs["coverage"]
        return result
    # Older portfolio snapshots replay without the advisory comparison.
    if posted:
        result["execution_review"] = execution_planning.review(market, assessment, winner)
    elif inputs.get("execution_review_version") == 1 and request["mode"] != "consolidate":
        limits = execution_options.LimitExchange(books, rates, fees, cash, market.gold)
        result["execution_review"] = execution_options.review(limits, paths, plan, winner)
    return result


class BalanceChanged(ValueError):
    pass


def _scan_gold(profile, started, stage):
    # An older gold reader has no stage keyword. Never retry an authoritative read.
    if getattr(trade_gold, "gold_shadow", None) is None:
        return trade_gold.confirmed(profile, started, manual_age=True)
    return trade_gold.confirmed(profile, started, manual_age=True, stage=stage)


def funding_snapshot(profile, state, wallet, *, stage="preview"):
    """Identical session, reservation and held-balance rules for preview and final sizing."""
    gold = _scan_gold(profile, state["started"], stage)
    pending = [json.loads(r["Prediction"])["best_loop"]["orders"]
               for r in trade_log.history(profile) if r.get("Status") == "Pending"]
    eligible = stash_coverage.funding_counts(wallet, stash_coverage.latest(profile))
    held = sorted(k for k, n in wallet.items() if n and k not in eligible)
    return gold, pending, held


def live_portfolio(scan_id, state, checklist, league, oldest, request, books, paths, rates, fees,
                   wallet, scan_timestamp, rows=None, evidence=None):
    base = scan_planner.path(PROFILE, SETTINGS.session, scan_id)
    gold, pending, held = funding_snapshot(PROFILE, state, wallet, stage="sizing")
    if not wallet or any(type(n) is not int or n < 0 for n in wallet.values()):
        raise ValueError("Check wallet quantities before sizing")
    inputs = dict(wallet=wallet, gold=gold, pending=pending, held=held, request=request,
                  search_version=SEARCH_VERSION, execution_review_version=1,
                  execution_model=execution_planning.VERSION,
                  fees={k: fees.get(k) for k in rates})
    if evidence and evidence["status"] == "partial":
        inputs["coverage"] = evidence
    protocol.write(base.with_suffix(".input.json"), inputs)
    protocol.mark("sizing")
    pool = {}
    with _sizing_progress.attempt(base.with_suffix(".progress.json")) as report:
        result = portfolio_result(books, rates, fees, paths, inputs, report, discovery_pool=pool)
    protocol.mark("revalidating")
    verify_live(state, checklist, league, oldest, request, evidence)
    latest, outstanding, recheck = funding_snapshot(PROFILE, state, wallet, stage="final")
    current_fees = load_gold_costs(CURRENCY_GOLD_LOOKUP_FILE)
    if any(current_fees.get(k) != v for k, v in inputs["fees"].items()):
        raise ValueError("Exchange fees changed. Rescan.")
    if (wallet != read_json(MY_CURRENCY_FILE) or pending != outstanding or held != recheck or
            any(gold[k] != latest[k] for k in ("session", "balance"))):
        raise BalanceChanged("Balances changed during sizing.")
    protocol.mark("revalidated")
    # Only the ledger join uses the original scan time. Posting can start now.
    ts = datetime.now(timezone.utc).isoformat()
    result.update(scan_id=scan_id, timestamp=ts, session=SETTINGS.session, scan_timestamp=scan_timestamp,
                  oldest_utc=oldest, gold_read=latest)
    if pool or result["best_loop"]:
        import desk_choices
        desk_choices.attach(books, inputs, result, evidence, pool)
        pool.clear()
    if winner := result["best_loop"]:
        result["sizing_wallet_id"] = trade_log.wallet_id(wallet)
        append_to_csv(OPPORTUNITY_LOG_FILE,
                      ["timestamp", "scan_id", "path_string", "start_currency", "investment_raw_units",
                       "investment_benchmark", "profit_benchmark", "gold_cost", "efficiency", "scale"],
                      [ts, scan_id, winner["path_string"], winner["start_currency"], winner["investment"],
                       winner["investment_benchmark"], winner["profit_benchmark"],
                       winner["gold_cost"], winner["efficiency"], winner["scale"]])
    if rows is not None:
        # This local comparison never changes the alert, journal or replay inputs.
        import desk_quotes
        try:
            protocol.write(base.with_suffix(".desk.json"), desk_quotes.snapshot(result, books, rows))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"[WARN] Desk comparison unavailable: {exc}")
    publish_alert(result)
    print(f"[PORTFOLIO] {request['mode']} | {result['search']} | {gold['balance']:,} gold")


def run_analysis(scan_id, *, replay_limits=None, balance_retry=0, scan_timestamp=None):
    """
    Loads data, runs finder and calculator, ranks all loops,
    and WRITES the BEST result to alert file.
    """
    print("\n" + "="*80)
    print(f"--- STARTING ANALYSIS FOR SCAN ID: {scan_id} ---")
    print(f"--- {datetime.now(timezone.utc).isoformat()} ---")
    print("="*80)

    # --- 1. Load Data ---
    print("\n[PHASE 1: LOAD & PREPARE DATA]")
    oldest = None
    limits = replay_limits
    request = evidence = None
    if SETTINGS.profile:
        league = verify_league(PROFILE, SHARED)["league"]
        state = read_json(SHARED / "run_state.json")
        if not matches_run({"scan_id": scan_id, "session": SETTINGS.session}, state, SETTINGS.session):
            print(" [SKIP] Completion belongs to a previous run or a superseded scan.")
            return
        try:
            protocol.mark("verifying")
            checklist, request = scan_planner.resolve(PROFILE, SHARED, state)
            done = coverage.terminal(SHARED, state, checklist, league, request)
            df = load_and_filter_data(DATA_FILE, scan_id)
            limits = checklist.get("trade_limits")
            if (request or {}).get("policy") == scan_planner.POLICY:
                from exchange_digits import DigitReader
                discovery = coverage.discovery(request)
                reader = _arrivals.finish(state, DigitReader()) if discovery else DigitReader()
                base = scan_planner.path(PROFILE, SETTINGS.session, scan_id)
                evidence, df = coverage.inspect(df, state, done, SHARED, check_captures, reader,
                                                discovery_plan=base if discovery else None)
                report = base.with_suffix(".coverage.json")
                if not discovery and evidence["status"] != "complete":
                    failed = next(m for m in evidence["markets"] if m["status"] != "verified")
                    if not balance_retry:
                        protocol.write(report, dict(evidence, status="rejected"))
                    raise ValueError(f"Unconfirmed {' / '.join(failed['pair'])}: {failed['reason']}. Rescan.")
                if balance_retry and protocol.read(report) != evidence:
                    raise ValueError("Market evidence changed during balance retry. Rescan.")
                if df is not None:
                    df, oldest = validated_books(df, coverage.usable_pairs(evidence))
                verify_live(state, checklist, league, oldest, request, evidence)
                if state.get("handoff"):
                    import early_check
                    history = early_check.archive_only(PROFILE, state, evidence, request)
                    protocol.write(report, evidence)
                    protocol.mark("coverage_saved")
                    return publish_alert(history)
                protocol.write(report, evidence)
                protocol.mark("coverage_saved")
                if df is None:
                    return publish_alert(coverage.empty_result(evidence, request))
            else:
                df, oldest = validated_books(df, expected_pairs(checklist))
                check_captures(df, scan_id, SHARED, league, session=SETTINGS.session)
                verify_live(state, checklist, league, oldest, request)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, ImportError) as error:
            return reject_scan(scan_id, error)
    else:
        df = load_and_filter_data(DATA_FILE, scan_id)
    if df is None:
        print(" [STOP] Failed to load data. Aborting analysis.")
        return

    graph, market_books, currencies = build_market_and_graph(df)
    if not graph:
        print(" [STOP] Market graph could not be built. Aborting analysis.")
        return

    edge_count = sum(len(inner_dict) for inner_dict in graph.values())
    print(f" [INFO] Loaded {len(currencies)} currencies and {edge_count} L1 trade edges (from {len(market_books)} books).")

    gold_cost_lookup = load_gold_costs(CURRENCY_GOLD_LOOKUP_FILE)
    print(f" [INFO] Loaded {len(gold_cost_lookup)} gold cost entries.")

    # --- 2. Build Rates & Log Them ---
    robust_rates = build_robust_benchmark_rates(market_books, currencies, BENCHMARK_CURRENCY)
    if SETTINGS.profile and any(not math.isfinite(r) or r <= 0 for r in robust_rates.values()):
        return reject_scan(scan_id, "Missing direct Divine benchmark")
    
    if evidence and evidence["status"] == "partial":
        print(f" [DISCOVERY] {evidence['verified']}/{evidence['requested']} verified, "
              f"{evidence['usable']} usable. Wallet valuations unchanged.")
    elif not balance_retry:
        print(f" [INFO] Logging {len(robust_rates)} robust rates to {ROBUST_RATES_LOG_FILE}...")
    ts = datetime.now(timezone.utc).isoformat()
    rates_header = ["timestamp", "scan_id", "currency", "value_in_benchmark", "benchmark_currency"]
    rates_logged = not evidence or evidence["status"] == "complete"
    for currency, rate in (() if balance_retry or not rates_logged else robust_rates.items()):
        if rate > 0: # Only log currencies we could value
            row = [ts, scan_id, currency, rate, BENCHMARK_CURRENCY]
            if not append_to_csv(ROBUST_RATES_LOG_FILE, rates_header, row):
                rates_logged = False

    # --- 3. Find Candidate Paths ---
    print("\n[PHASE 2: FIND CANDIDATE LOOPS]")
    portfolio_scan = (request or {}).get("policy") == scan_planner.POLICY
    all_candidate_paths = candidate_paths(graph, currencies, portfolio_scan=portfolio_scan)
    print(f" [INFO] Testing {len(all_candidate_paths)} distinct starting paths.")

    # --- 4. Simulate All Paths ---
    print("\n[PHASE 3: SIMULATE & RANK ALL LOOPS]")
    try:
        starting_investments = read_json(MY_CURRENCY_FILE)
        print(f" [INFO] Loaded starting investments from {MY_CURRENCY_FILE}")
    except (FileNotFoundError, json.JSONDecodeError) as e:
        print(f" [WARN] Could not load {MY_CURRENCY_FILE}. Using 0 for all balances. Error: {e}")
        starting_investments = {} # Fallback to empty

    # A complete price scan is useful even when it produces no trade. Replays
    # run with profile=None and cannot write the current league's wallet log.
    if SETTINGS.profile and rates_logged and not balance_retry and starting_investments:
        if portfolio_scan:
            try:
                base = scan_planner.path(PROFILE, SETTINGS.session, scan_id)
                protocol.write(base.with_suffix(".prices.json"), dict(scan_id=scan_id, oldest_utc=oldest))
            except OSError as error:
                print(f" [WARN] Could not save capture age for scan {scan_id}: {error}")
        try:
            market = wealth.Market("Scan", scan_id, ts, robust_rates)
            wealth.record(PROFILE, starting_investments, "Scan", market=market)
        except (OSError, ValueError, KeyError, csv.Error) as error:
            print(f" [WARN] Could not log wallet for scan {scan_id}: {error}")
    
    if portfolio_scan:
        scan_timestamp = scan_timestamp or ts
        try:
            return live_portfolio(scan_id, state, checklist, league, oldest, request, market_books,
                                  all_candidate_paths, robust_rates, gold_cost_lookup, starting_investments,
                                  scan_timestamp, rows=df, evidence=evidence)
        except (OSError, ValueError, TypeError, IndexError, KeyError, csv.Error) as error:
            changed = isinstance(error, BalanceChanged)
            if changed or str(error) in (trade_gold.REFRESH, trade_gold.OFFLINE):
                if balance_retry >= 2:
                    return reject_scan(scan_id, "Balances unstable. Books saved. Review and rescan.")
                problem = ("Balances changed. Rechecking saved books." if changed else
                           "Waiting for session gold. Show inventory in PoE or check the recorder.")
                return publish_alert(dict(scan_id=scan_id, session=SETTINGS.session, timestamp=ts,
                                          profitable=False, best_loop=None, oldest_utc=oldest,
                                          scan_timestamp=scan_timestamp, problem=problem,
                                          waiting_balance=balance_retry+1, coverage=evidence))
            return reject_scan(scan_id, error)

    # Legacy replays retain the historic scales and principal recovery policy.
    gold_cap = math.inf
    if limits:
        if any(type(gold_cost_lookup.get(c)) is not int or gold_cost_lookup[c] <= 0 for c in currencies):
            if SETTINGS.profile:
                return reject_scan(scan_id, "Missing exchange fee for a scanned currency")
            raise ValueError("Missing exchange fee for a scanned currency")
        gold_cap = limits["max_gold"]
        if SETTINGS.profile:
            try:
                gold = trade_gold.confirmed(PROFILE, state["started"])
            except ValueError as error:
                return reject_scan(scan_id, error)
            gold_cap = min(gold_cap, gold["balance"])
        print(f" [LIMIT] Up to {gold_cap:,} gold and {limits['max_divines']} Divine from holdings.")
    divine_stock = starting_investments.get(BENCHMARK_CURRENCY, 0)
    divines_to_convert = math.floor(divine_stock * 0.75) # Using 75% as in your script
    if limits:
        divines_to_convert = min(divines_to_convert, limits["max_divines"])
    print(f" [INFO] Using {divines_to_convert:,} {BENCHMARK_CURRENCY} (75% of {divine_stock:,}) as base for pre-trades.")

    ranked_loops = [] # Store all profitable loops for ranking
    over_budget = False

    if not all_candidate_paths:
        print(" [INFO] No candidate paths to simulate.")
    else:
        for i, path in enumerate(all_candidate_paths):
            start_currency = path[0]['have']
            print("\n" + "-"*60)
            print(f"Simulating Path {i+1}/{len(all_candidate_paths)}: {' → '.join(d['have'] for d in path)} → {start_currency}")
            
            # This list will hold the results for each scale (20%, 40%, etc.)
            path_scale_results = []
            
            # --- NEW INNER LOOP: Iterate over each investment scale ---
            stock = starting_investments.get(start_currency, 0)
            if limits and start_currency == BENCHMARK_CURRENCY:
                stock = min(stock, limits["max_divines"])
            for scale, held_amount, scaled_divines_to_convert in funding_sizes(path, stock, divines_to_convert):
                print(f"  --- Testing Scale: {scale*100:.0f}% ---")
                
                # --- New variables for portfolio logic ---
                test_investment = 0          # The amount of start_currency we begin the sim with
                test_initial_benchmark_value = 0.0   # The benchmark value of our starting capital
                test_pre_trade_gold_cost = 0.0
                test_pre_trade_log_line = None
                cost_of_conversion = 0
                
                # --- Calculate scaled investment values ---
                if start_currency == BENCHMARK_CURRENCY:
                    # Scale our existing benchmark stock
                    test_investment = held_amount
                    # Handle potential zero rate safely
                    test_initial_benchmark_value = test_investment * robust_rates.get(BENCHMARK_CURRENCY, 1.0) 
                    print(f"  [CALC] Loop starts with benchmark. Using {scale*100:.0f}% of existing stock: {test_investment:,} {start_currency}")
                
                else:
                    # Scale both conversion amount and existing stock
                    scaled_existing_stock_to_use = held_amount
                    
                    converted_amount = 0
                    
                    if scaled_divines_to_convert > 0:
                        try:
                            buy_book = market_books[BENCHMARK_CURRENCY][start_currency]['available_trades']
                            if not buy_book:
                                print(f"  [SKIP] No 'available_trades' book for {BENCHMARK_CURRENCY}→{start_currency}")
                                continue # Skip this scale if no pre-trade book
                            
                            converted_amount, cost_of_conversion = simulate_buy_step(scaled_divines_to_convert, buy_book)
                            
                            # Calculate pre-trade gold cost
                            gold_per_unit = gold_cost_lookup.get(start_currency, 0) or 0
                            test_pre_trade_gold_cost = gold_per_unit * converted_amount
                            test_pre_trade_log_line = f"  Pre-Trade ({scale*100:.0f}%): Spent {cost_of_conversion:,} {BENCHMARK_CURRENCY} → {converted_amount:,} {start_currency} ({test_pre_trade_gold_cost:,.0f}g)"
                            print(test_pre_trade_log_line)

                        except KeyError:
                            print(f"  [SKIP] No market book for {BENCHMARK_CURRENCY}→{start_currency}")
                            continue # Skip this scale
                    else:
                         print(f"  [CALC] Scaled divines to convert is 0. Using existing stock only.")
                    
                    # Total investment is what we converted + what we already had (scaled)
                    test_investment = converted_amount + scaled_existing_stock_to_use
                    
                    # The *value* of our investment is the cost of conversion + value of existing stock (scaled)
                    # Handle potential zero rate safely
                    existing_stock_value = scaled_existing_stock_to_use * robust_rates.get(start_currency, 0.0) 
                    test_initial_benchmark_value = cost_of_conversion + existing_stock_value
                    
                    print(f"  [CALC] Total Investment: {converted_amount:,} (converted) + {scaled_existing_stock_to_use:,} (existing) = {test_investment:,} {start_currency}")
                    print(f"  [CALC] Initial Value: {cost_of_conversion:,} (spent) + {existing_stock_value:,.2f} (existing) = {test_initial_benchmark_value:,.2f} {BENCHMARK_CURRENCY}")


                if test_investment <= 0:
                    print("  [SKIP] Calculated investment for this scale is 0.")
                    continue # Skip this scale

                orders = []
                if cost_of_conversion:
                    orders.append(dict(give=BENCHMARK_CURRENCY, take=start_currency,
                                       offered=cost_of_conversion, requested=converted_amount,
                                       fee=test_pre_trade_gold_cost))
                final_portfolio, total_gold_cost, log = simulate_path(
                    path, market_books, test_investment, gold_cost_lookup, 
                    test_pre_trade_gold_cost, test_pre_trade_log_line, orders
                )
                if not final_portfolio:
                    continue

                restoration_fee = recover_principal(final_portfolio, start_currency, held_amount,
                                                    cost_of_conversion, market_books, gold_cost_lookup, log, orders)
                if restoration_fee is None:
                    print("  [SKIP] The loop does not recover the original currency amounts.")
                    continue
                total_gold_cost += restoration_fee
                # Prices only value the surplus. A high reference price for a
                # leftover cannot compensate for lost units of the principal.
                surplus = dict(final_portfolio)
                surplus[start_currency] -= held_amount
                if cost_of_conversion:
                    surplus[BENCHMARK_CURRENCY] -= cost_of_conversion
                gains = {currency: units for currency, units in surplus.items() if units > 0}
                profit_in_benchmark = math.fsum(n * robust_rates.get(c, 0.0) for c, n in gains.items())
                if total_gold_cost > gold_cap:
                    over_budget |= profit_in_benchmark > 0
                    print(f"  [SKIP] {total_gold_cost:,} gold exceeds the {gold_cap:,} limit.")
                    continue
                final_benchmark_value = test_initial_benchmark_value + profit_in_benchmark
                if gains:
                    log.append("  Surplus: " + ", ".join(f"{n:,} {c}" for c, n in gains.items()))
                
                # --- Store results for this scale ---
                efficiency_per_mil = 0.0
                if profit_in_benchmark > 0:
                    if total_gold_cost > 0:
                        efficiency = profit_in_benchmark / total_gold_cost
                        efficiency_per_mil = efficiency * 1_000_000
                    else:
                        efficiency_per_mil = float('inf') # Positive profit, 0 cost
                # If profit is negative or zero, efficiency remains 0.0

                # Add the final result line to the log
                efficiency_str = f"{efficiency_per_mil:,.2f}" if efficiency_per_mil != float('inf') else "inf"
                result_line = f"  Result ({scale*100:.0f}%): {profit_in_benchmark:,.4f} {BENCHMARK_CURRENCY} profit (Gold: {total_gold_cost:,.0f}, {efficiency_str} DIV/1M gold)"
                log.append(result_line)
                
                # Print log for this scale
                print("\n".join(log))
                print(f"  Initial Value: {test_initial_benchmark_value:,.2f} {BENCHMARK_CURRENCY}")
                print(f"  Final Value:   {final_benchmark_value:,.2f} {BENCHMARK_CURRENCY}")
                print(result_line)

                path_string = ' → '.join(d['have'] for d in path) + ' → ' + path[0]['have']
                
                # Store all results for this scale, even if not profitable yet
                path_scale_results.append({
                    'scale': scale,
                    'path': path,
                    'path_string': path_string,
                    'start_currency': start_currency,
                    'investment': test_investment, # This is the raw amount of start_currency
                    'investment_benchmark': test_initial_benchmark_value, # This is the DIV value
                    'profit': None, # Raw profit is no longer a simple number
                    'surplus': gains,
                    'orders': orders,
                    'profit_benchmark': profit_in_benchmark,
                    'gold_cost': total_gold_cost,
                    'efficiency': efficiency_per_mil, # Storing the Div/M value
                    'steps': log
                })
            
            # --- End of inner loop (scales) ---
            
            # Now, find the best result *for this path* among all scales tested
            if not path_scale_results:
                print(" [INFO] No valid scales simulated for this path.")
                continue

            # Find the scale with the highest efficiency
            # We filter out non-positive efficiency first to handle potential float('inf') comparison issues if needed
            profitable_scales = [res for res in path_scale_results if res['efficiency'] > 0]
            
            if profitable_scales:
                best_result_for_path = max(profitable_scales, key=lambda x: x['efficiency'])
                print(f" [SUCCESS] Best scale for path is {best_result_for_path['scale']*100:.0f}% with efficiency: {best_result_for_path['efficiency']:,.2f}")
                ranked_loops.append(best_result_for_path)
            else:
                 # If no scale was profitable, check if any scale had zero profit (better than negative)
                 zero_profit_scales = [res for res in path_scale_results if res['profit_benchmark'] == 0]
                 if zero_profit_scales:
                     # If some broke even, pick the one with lowest gold cost
                     best_zero_result = min(zero_profit_scales, key=lambda x: x['gold_cost'])
                     print(f" [INFO] Path broke even at best scale {best_zero_result['scale']*100:.0f}% (Gold: {best_zero_result['gold_cost']:,.0f}). Not adding to ranked list.")
                 else:
                     # If all scales lost money, pick the one with highest (least negative) profit
                     worst_loss_result = max(path_scale_results, key=lambda x: x['profit_benchmark'])
                     print(f" [INFO] Path was not profitable at any scale. Best loss was at {worst_loss_result['scale']*100:.0f}% ({worst_loss_result['profit_benchmark']:,.2f} DIV).")

            print("-" * 60)

    # Simulation can outlive the quote or a recorder checkpoint.
    if SETTINGS.profile:
        try:
            verify_live(state, checklist, league, oldest, request)
            if request and (not starting_investments or read_json(MY_CURRENCY_FILE) != starting_investments):
                raise ValueError("Wallet changed during analysis. Check balances and rescan.")
            if limits:
                latest = trade_gold.confirmed(PROFILE, state["started"])
                if latest["session"] != gold["session"] or min(limits["max_gold"], latest["balance"]) != gold_cap:
                    raise ValueError("Available gold changed during analysis. Rescan.")
                gold = latest
        except (ValueError, OSError, KeyError, TypeError, IndexError) as error:
            return reject_scan(scan_id, error)

    # --- 5. Report & Save Results ---
    print("\n" + "="*80)
    print("[PHASE 4: FINAL RESULTS & REPORTING]")
    print(f" [INFO] Arbitrage Scan Complete. Found {len(ranked_loops)} modeled profitable starts.")
    
    ranked_loops.sort(key=lambda x: x['efficiency'], reverse=True)
    best_loop_data = ranked_loops[0] if ranked_loops else None
    if request:
        best_loop_data, plan = scan_planner.decision(request, ranked_loops)

    if best_loop_data:

        print("\n" + "!"*30 + " BEST LOOP FOUND " + "!"*30)
        print(f"  Path:         {best_loop_data['path_string']}")
        print(f"  Best Scale:   {best_loop_data['scale']*100:.0f}% of available capital")
        print(f"  Start Curr:   {best_loop_data['start_currency']}")
        print(f"  Start Size:   {best_loop_data['investment']:,} (Raw units)")
        print(f"  Invest (DIV): {best_loop_data['investment_benchmark']:,.2f} {BENCHMARK_CURRENCY}")
        print(f"  Profit (DIV): {best_loop_data['profit_benchmark']:,.4f} {BENCHMARK_CURRENCY}")
        print(f"  Gold Cost:    {best_loop_data['gold_cost']:,.0f}")
        print(f"  Efficiency:   {best_loop_data['efficiency']:,.2f} (Div/M)")
        print("!"*80 + "\n")

        # Log to CSV
        print(f" [INFO] Logging best loop to {OPPORTUNITY_LOG_FILE}...")
        log_header = [
            "timestamp", "scan_id", "path_string", "start_currency", 
            "investment_raw_units", "investment_benchmark", 
            "profit_benchmark", "gold_cost", "efficiency", "scale"
        ]
        log_row = [
            ts, scan_id, best_loop_data['path_string'], best_loop_data['start_currency'],
            best_loop_data['investment'], best_loop_data['investment_benchmark'],
            best_loop_data['profit_benchmark'], best_loop_data['gold_cost'],
            best_loop_data['efficiency'], best_loop_data['scale']
        ]
        append_to_csv(OPPORTUNITY_LOG_FILE, log_header, log_row)

    elif ranked_loops:
        print("[DISCOVERY] Candidates only. Manually refresh a route before trading.")
    else:
        print("\n" + "-"*30 + " NO PROFITABLE LOOPS FOUND " + "-"*30 + "\n")

    alert_data = {
        "scan_id": scan_id,
        "timestamp": ts,
        "profitable": bool(best_loop_data),
        "best_loop": best_loop_data
    }

    if SETTINGS.profile:
        alert_data.update(session=SETTINGS.session, oldest_utc=oldest)
        if request:
            alert_data["plan"] = plan
        if limits:
            alert_data.update(trade_limits=limits, gold_cap=gold_cap, gold_read=gold, over_budget=over_budget)
        if best_loop_data:
            alert_data["rates"] = robust_rates
    publish_alert(alert_data)
    
    print("\n" + "="*80)
    print(f"--- ANALYSIS COMPLETE FOR SCAN ID: {scan_id} ---")
    print("="*80 + "\n")


def retry_balance(state, current):
    """Only an unresolved, complete desk scan can be re-sized. Never initiate input."""
    record = protocol.read(ARBITRAGE_ALERT_FILE, {})
    attempt = record.get("waiting_balance")
    if (type(attempt) is not int or not 1 <= attempt <= 2 or record.get("profitable")
            or not matches_run(record, state, SETTINGS.session)):
        return
    try:
        config, request = scan_planner.resolve(PROFILE, SHARED, state)
        if not request or request.get("policy") != scan_planner.POLICY:
            raise ValueError("Scan policy changed. Rescan.")
        verify_live(state, config, state["league"], record["oldest_utc"], request, record.get("coverage"))
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        return reject_scan(current, exc)
    try:
        _scan_gold(PROFILE, state["started"], "retry")
    except ValueError:
        return
    # The normal path checks original frames, service, fees and balances again.
    run_analysis(current, balance_retry=attempt, scan_timestamp=record.get("scan_timestamp") or record["timestamp"])


def _check_capture(state):
    """A busy share proves neither a valid heartbeat nor an abandoned scan."""
    for delay in (.05, .1, None):
        try:
            if protocol.orphaned(SHARED, state):
                raise ValueError("Desktop scanner stopped reporting. Check capture and rescan.")
            return
        except PermissionError as error:
            if delay is None:
                # No result yet. Leave the cursor alone and poll all state again.
                print(f"[WATCHER] Scan {state['last_scan_id']} heartbeat unavailable "
                      f"({error}). Will check again next poll.")
                return
            time.sleep(delay)


def _read_arrivals(state):
    if (not state.get("capture_id") or state.get("phase") != "capturing"
            or not scan_planner.planned(state.get("session"))):
        return
    try:
        request = scan_planner.snapshot(PROFILE, state["session"], state["last_scan_id"])
        if coverage.discovery(request) and request["pairs"] == state["pairs"]:
            from exchange_digits import DigitReader
            _arrivals.advance(SHARED, state, DigitReader)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, ImportError) as exc:
        # Pre-reading is optional. The final pass must retry the original image.
        print(f"[WATCHER] Deferring image verification until completion: {exc}")


def poll_scan():
    """Retire orphaned live requests once, even if the laptop never comes back."""
    previous = get_last_processed_scan()
    poll = protocol.clock()
    done = get_latest_complete_scan()
    receipt = protocol.clock()
    if SETTINGS.profile:
        state = protocol.read(SHARED / "run_state.json", {})
        current = state.get("last_scan_id", -1)
        if current <= previous:
            if (current == previous == done and state.get("phase") == "finished"
                    and state.get("session") == SETTINGS.session and scan_planner.planned(SETTINGS.session)):
                retry_balance(state, current)
            return
        # A stop between publishing the outcome and advancing the cursor
        # must not turn the same terminal request into a second alert.
        if state.get("session") == SETTINGS.session and state.get("service"):
            try:
                published = protocol.read(ARBITRAGE_ALERT_FILE, {})
            except ValueError:
                published = {}  # An unreadable previous alert cannot prove completion.
            if matches_run(published, state, SETTINGS.session):
                _retire_scan(current, state)
                return
            if done != current:
                try:
                    if protocol.service_id(SHARED, state["league"]) != state["service"]:
                        raise ValueError("OCR restarted. Wait for recovery and rescan.")
                    _check_capture(state)
                    _read_arrivals(state)
                except ValueError as error:
                    reject_scan(current, error)
                    _retire_scan(current, state)
        if done != current:
            return
    if done > previous:
        print(f"[WATCHER] OCR finished scan {done} (last processed: {previous})")
        if SETTINGS.profile and current == done:
            with protocol.timed(PROFILE / "live", state, "watcher") as trace:
                trace.mark("poll", at=poll)
                trace.mark("receipt", at=receipt)
                run_analysis(done)
        else:
            run_analysis(done)
        _retire_scan(done, state if SETTINGS.profile and current == done else {})


# --- Main Watcher Loop ---
def main():
    """Main watcher loop."""
    from session import scan_stopping, wait_or_stop
    print("="*80)
    print("--- Arbitrage Watcher Service STARTED ---")
    print(f"--- {datetime.now().isoformat()} ---")
    print(f"Monitoring {OCR_COMPLETE_FILE} for new completed scans...")
    print(f"Checking every {POLL_INTERVAL_SECONDS} seconds. Press CTRL+C to stop.")
    print("="*80)

    while not scan_stopping():
        try:
            poll_scan()
            wait_or_stop(POLL_INTERVAL_SECONDS)

        except KeyboardInterrupt:
            print("\n[WATCHER] Shutdown signal received. Stopping service...")
            break
        except Exception as e:
            print(f"\n" + "!"*80)
            print(f" [FATAL ERROR] An unexpected error occurred in the watcher loop: {e}")
            print(f" Error Type: {type(e)}")
            import traceback
            traceback.print_exc()
            print("!"*80)
            print("[WATCHER] Restarting watcher in 10 seconds...")
            wait_or_stop(10)

if __name__ == "__main__":
    main()
