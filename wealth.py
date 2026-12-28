"""One league wallet, valued for reporting only. Never supplies trade prices."""
import csv
import json
import math
import os
import sqlite3
from collections import Counter, deque
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from ascan_settings import read_json
from gold_sessions import period_starts
import inventory_value


DIV, EX = "Divine Orb", "Exalted Orb"
FIELDS = ("Timestamp", "Event", "ScanID", "ScanDiv", "ScanPriced", "ReferenceUTC",
          "Priced", "Held", "TotalDiv", "TotalEx", "BalanceRead")


@dataclass(frozen=True)
class Market:
    source: str
    scan_id: int
    stamp: str
    rates: dict


def value_wallet(wallet, reference, scanned):
    """Mark each positive balance once. Convert the whole sum at one Ex/Div rate."""
    if not wallet or any(type(n) is not int or n < 0 for n in wallet.values()):
        raise ValueError("Use nonnegative whole currency balances")
    rates = {**reference, **scanned, DIV: 1.0}
    held = {name: n for name, n in wallet.items() if n}
    if any(type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0
           for rate in rates.values()):
        raise ValueError("Invalid wallet price")
    items = {name: n * rates[name] for name, n in held.items() if name in rates}
    matched = items.keys() & scanned.keys()
    total = math.fsum(items.values())
    return dict(items=items, missing=sorted(held.keys() - items.keys()), rates=rates,
                Held=len(held), Priced=len(items), ScanPriced=len(matched),
                ScanDiv=math.fsum(items[k] for k in matched) if scanned else None,
                TotalDiv=total if items or not held else None,
                TotalEx=total / rates[EX] if EX in rates and (items or not held) else None)


def _gold_snapshot(folder):
    """Reuse the existing passive monitor. Gold is separate from currency value."""
    db_file = folder / "observations.sqlite3"
    session = None
    if db_file.is_file():
        try:
            with closing(sqlite3.connect(db_file.resolve().as_uri() + "?mode=ro", uri=True,
                                         timeout=0.1)) as db:
                db.execute("BEGIN")
                row = db.execute("SELECT balance, observed_utc FROM wallet ORDER BY rowid DESC LIMIT 1").fetchone()
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='gold_sessions'").fetchone():
                    session = db.execute("SELECT id,start,ended FROM gold_sessions ORDER BY start DESC LIMIT 1").fetchone()
            if row:
                return row[0], row[1], session
        except sqlite3.Error:
            pass
    manual = folder / "gold.json"
    return read_json(manual)["gold"] if manual.is_file() else None, None, session


def gold_balance(folder):
    return _gold_snapshot(folder)[:2]


def latest_reference(folder, when):
    league = read_json(folder / "league.json")
    for path in sorted((folder / "snapshots").glob("*.json"), reverse=True):
        try:
            data = read_json(path)
            if (data["league"] == league["league"] and data["start_utc"] == league["start_utc"]
                    and datetime.fromisoformat(data["checked_utc"]) <= when):
                return data["divine_per_unit"], data["checked_utc"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return {}, None


def check_quote_loss(folder, wallet, rates, stamp):
    """Give a transient feed gap two retries. Never splice different quote times."""
    previous, checked = latest_reference(folder, stamp)
    if not checked or stamp - datetime.fromisoformat(checked) >= timedelta(minutes=90):
        return
    lost = {k for k, quantity in wallet.items() if quantity and k in previous and k not in rates}
    if lost:
        _, market = recent(folder)
        if market:
            lost.difference_update(market.rates)
        if lost:
            raise ValueError(f"Missing wallet prices for {', '.join(sorted(lost))}. "
                             f"Kept reference from {checked} pending a complete refresh.")


def read_rates(path, scan_id):
    rates = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["scan_id"] == str(scan_id) and row["benchmark_currency"] == DIV:
                rates[row["currency"]] = float(row["value_in_benchmark"])
    if rates.get(DIV) != 1:
        raise ValueError(f"Missing Divine rate for scan {scan_id}")
    return rates


def ledger(folder):
    return folder / "live" / "wealth_log.csv"


def _counts(row):
    return {k: int(n) for k, n in row.items() if k not in FIELDS and n and n != "0"}


class _Changes:
    """Collect receipts once and value the same timed units as the session review."""
    def __init__(self, session, now=None):
        self.session = session
        self.current = None
        self.starts = period_starts(now or datetime.now())
        self.receipts = []
        self.between = {}  # Signed quantities at first confirmation, never a balance edit.

    def observe(self, row):
        entry = inventory_value.receipt(row, self.current, _counts)
        if entry is None:
            return
        stamp, counts, _ = entry
        if self.session and self.session[2] is not None and stamp > self.session[2]:
            return
        self.receipts.append(entry)
        self.current = counts

    def totals(self, wallet, rates, moves=()):
        if self.current != {k: n for k, n in wallet.items() if n}:
            return {}
        events = inventory_value.performance(self.receipts, moves, self.between)
        stamp = max((m["t"] for m in events), default=None)

        def change(cutoff):
            if cutoff is None or EX not in rates:
                return None
            diff = Counter()
            for m in events:
                if m["t"] >= cutoff:
                    diff[m["item"]] += m["delta"]
            # Unchanged unpriced quantities cancel before valuation.
            if any(n and k not in rates for k, n in diff.items()):
                return None
            return math.fsum(n * rates[k] for k, n in diff.items() if n) / rates[EX]

        start = self.session[1] if self.session else None
        return dict(SessionID=self.session[0] if self.session else None, SessionStart=start,
                    SessionEx=change(start), ChangeEx=change(stamp), ChangedAt=stamp,
                    PeriodStarts=self.starts, PeriodEx={k: change(v) for k, v in self.starts.items()})



def _scope_receipt(row):
    raw = row.get("BalanceRead")
    if row.get("Event") == "Inventory" and raw and ("currency_partial" in raw or "scope_recovery" in raw):
        try:
            audit = json.loads(raw)
            if isinstance(audit, dict) and (audit.get("source") == "currency_partial"
                                            or audit.get("scope_recovery") and audit.get("unchanged")):
                return audit
        except ValueError:
            pass
    return {}


def recent(folder, *, changes=None):
    """Only a recorded complete scan can select a price batch for display."""
    rows = deque(maxlen=23)
    batches = []
    if ledger(folder).exists():
        with ledger(folder).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                if not _scope_receipt(row).get("unchanged"):
                    rows.append(row)
                if changes is not None:
                    changes.observe(row)
                if row.get("Event") in ("Scan", "Replay"):
                    batches.append(row)
    # Prefer the last successful live market. A later offline replay never displaces it.
    batches.sort(key=lambda r: (r["Event"] == "Scan", r["Timestamp"]), reverse=True)
    for selected in batches:
        try:
            scan = int(selected["ScanID"])
            path = (folder / "live" / "robust_rates_log.csv" if selected["Event"] == "Scan"
                    else folder / "replays" / f"scan_{scan:06d}" / "rates.csv")
            rates = read_rates(path, scan)
            if any(not math.isfinite(rate) or rate <= 0 for rate in rates.values()):
                continue
            # A truncated rate log must not silently switch individual scan prices
            # to website prices. Compare coverage against the saved wallet.
            required = int(selected["ScanPriced"])
            if sum(int(selected.get(k) or 0) > 0 for k in rates) != required:
                continue
            return rows, Market(selected["Event"], scan, selected["Timestamp"], rates)
        except (OSError, ValueError, TypeError, KeyError, csv.Error):
            continue
    return rows, None


@contextmanager
def _writer(path):
    # Wallet edits and scan completions arrive from different Windows processes.
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def record(folder, wallet, event, *, market=None, when=None, audit=None):
    """Keep the existing wide balance CSV. Add valuation columns and new holdings safely."""
    if event in ("Scan", "Replay"):
        if market is None or market.source != event:
            raise ValueError("Missing completed market")
        when = datetime.fromisoformat(market.stamp)
    elif event in ("Edit", "Refresh", "Inventory"):
        _, market = recent(folder)
    elif event != "Reference":
        raise ValueError("Unknown wallet event")
    when = when or datetime.now(timezone.utc)
    reference, stamp = latest_reference(folder, when)
    mark = value_wallet(wallet, reference, market.rates if market else {})
    if set(wallet).intersection(FIELDS):
        raise ValueError("Currency name conflicts with wealth columns")
    entry = {key: mark.get(key) for key in FIELDS}
    entry.update(wallet)
    entry.update(Timestamp=when.astimezone(timezone.utc).isoformat(), Event=event,
                 ScanID=market.scan_id if market else None, ReferenceUTC=stamp)
    if audit:
        entry["BalanceRead"] = json.dumps(audit, separators=(",", ":"))
    path = ledger(folder)
    with _writer(path):
        header, previous = [], []
        if path.exists():
            with path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                header = reader.fieldnames or []
                if event != "Inventory" or not set(entry) <= set(header):
                    previous = list(reader)
        if event in ("Scan", "Replay") and any(
                row.get("Event") in ("Replay", "Scan") and row.get("ScanID") == str(market.scan_id)
                for row in previous):
            return False
        if event in ("Reference", "Refresh") and any(
                row.get("Event") in ("Reference", "Refresh") and row.get("ReferenceUTC") == stamp
                for row in previous):
            return False
        if set(entry) <= set(header):
            with path.open("a", encoding="utf-8", newline="") as stream:
                csv.DictWriter(stream, fieldnames=header, restval=0).writerow(entry)
        else:
            fields = [*FIELDS, *sorted((set(header) | set(wallet)) - set(FIELDS))]
            with NamedTemporaryFile("w", dir=path.parent, delete=False, newline="",
                                    encoding="utf-8") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(previous)
                writer.writerow(entry)
            Path(stream.name).replace(path)
    return True


def last_read(folder, *, edits=None):
    """Audit data is attached to the balance change in the existing history."""
    if not ledger(folder).exists():
        return None
    with ledger(folder).open(encoding="utf-8-sig", newline="") as stream:
        last = prior = None
        for row in csv.DictReader(stream):
            if row.get("BalanceRead"):
                last = row["BalanceRead"]
                if edits is not None:
                    edits.clear()  # scoped corrections travel with the audit
            if edits is not None and row.get("Event") in ("Reference", "Inventory", "Edit"):
                if row["Event"] == "Edit":
                    before, after = _counts(prior or {}), _counts(row)
                    edits.update({k: row["Timestamp"] for k in before.keys() | after.keys()
                                  if before.get(k) != after.get(k)})
                prior = row
        return json.loads(last) if last else None


def save_balances(folder, previous, updated, *, audit=None):
    """Both F5 and the tab reader use the same guarded wallet and history write."""
    if not updated or not previous.keys() <= updated.keys() or any(
            type(n) is not int or n < 0 for n in updated.values()):
        raise ValueError("Keep existing currency names and use nonnegative whole counts.")
    path = folder / "my_currency.json"
    with _writer(path):
        original = path.read_bytes()
        if json.loads(original) != previous:
            raise ValueError("Wallet changed. Reopen the audit or rescan before saving.")
        if updated == previous:
            if audit and (audit.get("source") == "currency_partial" or audit.get("scope_recovery")):
                # Preserve scoped freshness and funding holds across reloads.
                # Standalone ascan may have no database for a clear recovery.
                record(folder, updated, "Inventory", audit=audit)
            return False
        tmp = path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
            try:
                event = "Inventory" if audit and not audit.get("partial_edit") else "Edit"
                record(folder, updated, event, audit=audit)
            except Exception:
                if read_json(path) == updated:
                    tmp.write_bytes(original)
                    tmp.replace(path)
                raise
        finally:
            tmp.unlink(missing_ok=True)
    return True


def local_time(stamp):
    return datetime.fromisoformat(stamp).astimezone().strftime("%m/%d %H:%M")


@dataclass(frozen=True)
class HistoryEntry:
    stamp: str
    label: str
    recorded_div: float | None
    recorded_ex: float | None
    latest_div: float | None
    latest_ex: float | None
    recorded_partial: bool
    latest_partial: bool

    def amounts(self, unit="Div"):
        def amount(value, partial):
            text = "-" if value is None else format(value, ",.4f" if unit == "Div" else ",.2f")
            return text + ("*" if partial else "")
        return (amount(self.recorded_div if unit == "Div" else self.recorded_ex, self.recorded_partial),
                amount(self.latest_div if unit == "Div" else self.latest_ex, self.latest_partial))


@dataclass(frozen=True)
class WalletReport:
    wallet: dict
    saved: str
    mark: dict
    market: Market | None
    reference_stamp: str | None
    gold: int | None
    observed: str | None
    history: tuple[HistoryEntry, ...]
    receipts: tuple = ()
    movements: tuple = ()
    between: dict = field(default_factory=dict)

    def sources(self):
        """Partition the total exactly once. Divine is the unit before the first scan."""
        items = self.mark["items"]
        scanned = self.market.rates if self.market else {}
        if self.market:
            yield (f"{self.market.source} {self.market.scan_id}", self.market.stamp,
                   self.mark["ScanPriced"], self.mark["ScanDiv"])
        elif DIV in items:
            yield "Divine Orb", None, 1, items[DIV]
        remaining = items.keys() - scanned.keys() - {DIV}
        if self.reference_stamp:
            yield "poe.ninja", self.reference_stamp, len(remaining), math.fsum(items[k] for k in remaining)


def report(folder, *, db=None, now=None):
    """A display can share its read transaction with the gold and inventory replay."""
    return _report(folder, db, now, saved_only=False)


def saved_report(folder, now=None):
    """Saved quantities at the same marks, without recorder replay or inferred income."""
    return _report(folder, None, now, saved_only=True)


def _report(folder, db, now, *, saved_only):
    if db is None:
        gold, observed, session = _gold_snapshot(folder)
    else:
        latest = db.execute("SELECT balance, observed_utc FROM wallet ORDER BY rowid DESC LIMIT 1").fetchone()
        gold, observed = latest or (None, None)
        session = db.execute("SELECT id,start,ended FROM gold_sessions ORDER BY start DESC LIMIT 1").fetchone()
    now = now or datetime.now()
    wallet_path = folder / "my_currency.json"
    wallet = read_json(wallet_path)
    saved = datetime.fromtimestamp(wallet_path.stat().st_mtime, timezone.utc).isoformat()
    changes = _Changes(session, now)
    history, market = recent(folder, changes=changes)
    reference, stamp = latest_reference(folder, now.astimezone(timezone.utc))
    rates = market.rates if market else {}
    moves = []
    timing_available = not saved_only
    if not saved_only and changes.current == {k: n for k, n in wallet.items() if n}:
        if db is not None:
            moves = inventory_value.recent_in_snapshot(db, changes)
        else:
            try:
                moves = inventory_value.recent(folder, changes)
            except (sqlite3.Error, ValueError, TypeError, AttributeError, KeyError, OSError):
                # An unavailable recorder cannot establish which changes cross
                # session boundaries. Keep wealth visible and withhold performance.
                timing_available = False
    projected = inventory_value.adjusted(wallet, moves)
    mark = value_wallet(projected or {DIV: 0}, reference, rates)
    if any(m["confirmed"] is None for m in moves):
        mark["BagEstimate"] = True
        mark["Projected"] = projected
    if saved_only and session:
        mark.update(SessionID=session[0], SessionStart=session[1])
    if timing_available:
        mark.update(changes.totals(wallet, mark["rates"], moves))
    entries = []
    for row in reversed(history):
        event = row.get("Event") or "Edit"
        label = {"Reference": "Starting prices", "Refresh": "Price refresh", "Edit": "Wallet edit",
                 "Inventory": "Balance scan"}.get(event, event)
        if _scope_receipt(row):
            label = "Partial check"
        if event in ("Scan", "Replay"):
            label += " " + row["ScanID"]
        amounts = _counts(row) or {DIV: 0}
        repriced = value_wallet(amounts, reference, rates)
        entries.append(HistoryEntry(
            row["Timestamp"], label,
            float(row["TotalDiv"]) if row.get("TotalDiv") else None,
            float(row["TotalEx"]) if row.get("TotalEx") else None,
            repriced["TotalDiv"], repriced["TotalEx"], row.get("Priced") != row.get("Held"), bool(repriced["missing"])))
    return WalletReport(wallet, saved, mark, market, stamp, gold, observed, tuple(entries),
                        tuple(changes.receipts), tuple(moves), changes.between)


def display_lines(folder, *, details=False):
    view = report(folder)
    wallet, mark, market = view.mark.get("Projected", view.wallet), view.mark, view.market
    total, ex = mark["TotalDiv"], mark["TotalEx"]
    lines = []
    if details:
        lines.append(f"{'Currency':<30} {'Count':>6} {'Div':>9} {'Ex':>10}  Source")
        for name in sorted(mark["items"], key=mark["items"].get, reverse=True):
            value = mark["items"][name]
            source = market.source if market and name in market.rates else "poe.ninja"
            if name == DIV:
                source = "Unit"
            amount_ex = f"{value / mark['rates'][EX]:.2f}" if ex is not None else "-"
            lines.append(f"{name:<30} {wallet[name]:>6} {value:>9.4f} {amount_ex:>10}  {source}")
        if mark["missing"]:
            lines.append("Excluded, no price: " + ", ".join(mark["missing"]))
        lines.append("")
    lines.append(f"{total:.4f} Div" if total is not None else "Awaiting prices")
    if ex is not None:
        lines[-1] += f"  |  {ex:,.2f} Ex"
    lines.append(f"{mark['Priced']}/{mark['Held']} priced  |  {len(mark['missing'])} excluded")
    if mark.get("BagEstimate"):
        lines.append("Includes inventory estimate pending a combined check")
    lines.append(f"Wallet saved  |  {local_time(view.saved)}")
    if not market:
        lines.append("Awaiting first complete scan")
    for name, at, count, value in view.sources():
        lines.append(f"{name:<17} {local_time(at) if at else 'Base unit':<12} {count:>3} priced  {value:>10,.4f} Div")
    if view.gold is not None:
        lines.append(f"Gold {view.gold:,}  |  " + (local_time(view.observed) if view.observed else "manual"))
    lines += ["", f"{'Event':<17} {'Local time':<12} {'Recorded (Div)':>16} {'Latest rates (Div)':>19}"]
    for row in view.history:
        then, current = row.amounts()
        lines.append(f"{row.label:<17} {local_time(row.stamp):<12} {then:>16} {current:>19}")
    if any(r.recorded_partial or r.latest_partial for r in view.history):
        lines.append("* Partial estimate")
    return lines
