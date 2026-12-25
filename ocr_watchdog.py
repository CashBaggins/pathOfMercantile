import argparse
import os
import re
import math
from html import unescape
from html.parser import HTMLParser
import shutil
import time
import json
import csv
from datetime import datetime, timezone
from pathlib import Path
import threading
from uuid import uuid4

import scan_protocol as protocol


def wait_for_file_stable(file_path, stability_delay_sec=0.5, max_wait_sec=5.0):
    """Waits for a file to stop growing."""
    start_time = time.time()
    while time.time() - start_time < max_wait_sec:
        try:
            last_size = os.path.getsize(file_path)
            time.sleep(stability_delay_sec)
            current_size = os.path.getsize(file_path)

            if last_size == current_size and current_size > 0:
                print(f"   [INFO] File '{os.path.basename(file_path)}' is stable at {current_size} bytes.")
                return True
            elif current_size == 0:
                print(f"   [INFO] Waiting for '{os.path.basename(file_path)}' to be written (size 0)...")
            else:
                print(f"   [INFO] File '{os.path.basename(file_path)}' is still writing...")

        except FileNotFoundError:
            print(f"   [INFO] Waiting for '{os.path.basename(file_path)}' to appear...")
            time.sleep(stability_delay_sec)
        except Exception as e:
            print(f"   [WARN] Error checking file stability for {os.path.basename(file_path)}: {e}")
            return False

    print(f"   [ERROR] File '{os.path.basename(file_path)}' did not stabilize after {max_wait_sec}s.")
    return False

def setup_local_extractor():
    """Initializes the DocumentExtractor."""
    from docstrange import DocumentExtractor
    print("Initializing the document extractor in local GPU mode...")
    try:
        extractor = DocumentExtractor(
            gpu=True,
            preserve_layout=True,
            ocr_enabled=True
        )
        print("Extractor initialized successfully.")
        return extractor
    except RuntimeError as e:
        print(f"CRITICAL ERROR: Could not initialize in GPU mode.")
        print(f"   Reason: {e}")
        return None

SIDES = ("available_trades", "competing_trades")
HEADER = ("scan_id", "lot_id", "timestamp_utc", "currency_want", "currency_have",
          "trade_type", "row_num", "ratio", "stock")
INTEGER = r"(?:\d+|\d{1,3}(?:,\d{3})+)"
NUMBER = INTEGER + r"(?:\.\d+)?"


class TradeTables(HTMLParser):
    """Read either th or td headings, allowing inline formatting and thead/tbody."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.books = {}
        self.table = self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.table is not None:
                raise ValueError("Nested OCR table")
            self.table = []
        elif tag == "tr":
            if self.table is None or self.row is not None:
                raise ValueError("Malformed OCR row")
            self.row = []
        elif tag in ("td", "th"):
            if self.row is None or self.cell is not None:
                raise ValueError("Malformed OCR cell")
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        elif self.table is not None and data.strip():
            raise ValueError("Unexpected text inside trade table")

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            if self.cell is None:
                raise ValueError("Unexpected cell end")
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr":
            if self.row is None or self.cell is not None:
                raise ValueError("Incomplete OCR row")
            self.table.append(self.row)
            self.row = None
        elif tag == "table":
            if self.row is not None or not self.table or len(self.table[0]) != 1:
                raise ValueError("Incomplete trade table")
            side = self.table[0][0].lower().replace(" ", "_")
            if side not in SIDES or side in self.books:
                raise ValueError("Unknown or repeated trade side")
            if len(self.table) < 3 or [s.lower() for s in self.table[1]] != ["ratio", "stock"]:
                raise ValueError("Missing Ratio / Stock header or data")
            self.books[side] = [{"ratio": ratio, "stock": stock} for ratio, stock in self.table[2:]]
            self.table = None


def parse_ratio(value):
    parts = [part.strip() for part in str(value).split(":")]
    if len(parts) > 2 or not all(re.fullmatch(NUMBER, part) for part in parts):
        raise ValueError(f"Invalid ratio: {value!r}")
    values = [float(part.replace(",", "")) for part in parts]
    if not all(math.isfinite(n) and n > 0 for n in values):
        raise ValueError(f"Nonpositive or nonfinite ratio: {value!r}")
    ratio = values[0] / values[1] if len(values) == 2 else values[0]
    if not math.isfinite(ratio) or ratio <= 0:
        raise ValueError("Ratio out of range")
    return ratio


def markdown_tables(text):
    """Read DocStrange's two named pipe tables without guessing missing cells."""
    books = {}
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    index = 0

    def cells(line):
        parts = line.removeprefix("|").removesuffix("|").split("|")
        if len(parts) != 2:
            raise ValueError("Expected two Markdown columns")
        return [unescape(part.strip()) for part in parts]

    while index < len(lines):
        heading = re.fullmatch(r"(?:#{1,6}\s+)?(\*\*)?(available|competing)\s+trades(?(1)\*\*)",
                               lines[index], re.I)
        if not heading or index + 2 >= len(lines):
            raise ValueError("Missing Markdown trade table heading or columns")
        side = heading[2].lower() + "_trades"
        if side in books:
            raise ValueError("Repeated Markdown trade side")
        if ([s.lower() for s in cells(lines[index+1])] != ["ratio", "stock"]
                or not all(re.fullmatch(r":?-{3,}:?", s) for s in cells(lines[index+2]))):
            raise ValueError("Invalid Markdown trade table header")
        rows = books[side] = []
        index += 3
        while index < len(lines) and "|" in lines[index]:
            ratio, stock = cells(lines[index])
            rows.append({"ratio": ratio, "stock": stock})
            index += 1
    return books


def parse_book(text):
    text = text.strip().removeprefix("\ufeff").strip()
    fence = re.fullmatch(r"\x60{3}(?:html|json|markdown|md)?\s*(.*?)\s*\x60{3}", text, re.I | re.S)
    if fence:
        text = fence.group(1)
    if text.startswith("<"):
        parser = TradeTables()
        parser.feed(text)
        parser.close()
        if parser.table is not None:
            raise ValueError("Truncated OCR table")
        data = parser.books
    elif text.startswith("{"):
        return validate_book(json.loads(text))
    else:
        data = markdown_tables(text)
    return validate_book(data, require_separator=True)


def validate_book(data, require_separator=False):
    if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in SIDES):
        raise ValueError("Expected available_trades and competing_trades")
    result = {}
    for side, sign in zip(SIDES, "<>"):
        rows = result[side] = []
        for i, entry in enumerate(data[side]):
            if not isinstance(entry, dict) or not {"ratio", "stock"} <= entry.keys():
                raise ValueError(f"Malformed {side} row {i+1}")
            raw = str(entry["ratio"]).strip()
            if raw.startswith(("<", ">")):
                if raw[0] != sign or i != len(data[side])-1 or not rows:
                    raise ValueError("Misplaced aggregate")
                continue  # deeper stock is not available at the last quoted price
            if require_separator and raw.count(":") != 1:
                raise ValueError("Missing ratio separator")
            ratio = parse_ratio(raw)
            stock = str(entry["stock"]).strip()
            if not re.fullmatch(INTEGER, stock) or int(stock.replace(",", "")) <= 0:
                raise ValueError(f"Invalid stock: {stock!r}")
            if len(rows) >= 5:
                raise ValueError("Unexpected sixth price level")
            if rows and (ratio > rows[-1][0] if sign == "<" else ratio < rows[-1][0]):
                raise ValueError(f"Out-of-order {side} prices")
            rows.append((ratio, int(stock.replace(",", ""))))
        if not rows:
            raise ValueError(f"Missing {side} depth")
    return result


class BookReader:
    """Use the fixed-layout reader when requested. Fall back on whole frames only."""
    def __init__(self, digits_first=False):
        self.digits = self.model = None
        if digits_first:
            try:
                from exchange_digits import DigitReader
                self.digits = DigitReader()
                print("[OCR] Digits first. DocStrange loads only on fallback.")
            except (ImportError, OSError, ValueError) as error:
                print(f"[OCR] Digit reader unavailable: {error}. Using DocStrange.")
        if self.digits is None:
            self.load_model()

    def load_model(self):
        if self.model is None:
            self.model = setup_local_extractor()
        if self.model is None:
            raise RuntimeError("Could not initialize DocumentExtractor")

    def read(self, path):
        if self.digits is not None:
            try:
                book = self.digits.read(path)
                print("[OCR] Digit reader accepted both sides.")
                return book
            except (ValueError, OSError) as error:
                print(f"[OCR] Falling back to DocStrange: {error}")
        self.load_model()
        text = self.model.extract(str(path)).extract_text().strip()
        try:
            return parse_book(text)
        except ValueError:
            raw = Path(path).parent.parent / "failed" / f"{Path(path).stem}.ocr.txt"
            if raw.exists():
                raw = Path(path).parent.parent / "failed" / f"{Path(path).stem}-{uuid4().hex}.ocr.txt"
            raw.write_text(text, encoding="utf-8")
            print(f"   --- OCR Raw Output ---\n{text}\n   --------------------")
            raise


def transform_and_save_data(books, screenshot_filename, scan_metadata, output_csv_path):
    """Write both validated sides as one batch."""
    fields = [scan_metadata[key] for key in HEADER[:5]]
    if fields[1] != Path(screenshot_filename).stem:
        raise ValueError("Screenshot and metadata lot IDs differ")
    with open(output_csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if f.tell() == 0:
            writer.writerow(HEADER)
        for side in SIDES:
            for i, (ratio, stock) in enumerate(books[side], 1):
                writer.writerow([*fields, side, i, ratio, stock])


def archive(files, destination):
    """Never overwrite the first copy, including on duplicate or malformed input."""
    existing = [p for p in files if p.exists()]
    if any((destination / p.name).exists() for p in existing):
        destination = destination.parent / "failed" / ("duplicate-" + uuid4().hex)
        destination.mkdir()
    for path in existing:
        path.rename(destination / path.name)


def committed(table, meta):
    """Recover a stop between publishing the CSV and moving the two originals."""
    if not table.exists():
        return False
    with table.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames and tuple(reader.fieldnames) != HEADER:
            raise RuntimeError("Unexpected market CSV header. Check the league folder.")
        rows = [r for r in reader if r["lot_id"] == meta["lot_id"]]
    if not rows:
        return False
    if (any(r[k] != str(meta[k]) for r in rows for k in HEADER[:5])
            or {r["trade_type"] for r in rows} != set(SIDES)):
        raise ValueError("Conflicting or partial existing lot")
    for side in SIDES:
        levels = [r["row_num"] for r in rows if r["trade_type"] == side]
        if not 1 <= len(levels) <= 5 or levels != [str(i+1) for i in range(len(levels))]:
            raise ValueError("Conflicting or partial existing levels")
    return True


def process_screenshot_job(png_path, extractor, *, validate=None, trace=None):
    def mark(name):
        if trace:
            trace.mark(name, png_path.stem)

    mark("job_start")
    root = png_path.parent.parent
    table, completed = root / "market_data.csv", root / "completed"
    lot = png_path.stem
    sidecar = png_path.with_suffix(".json")
    files = [png_path, sidecar]
    try:
        meta = protocol.read(sidecar)
        if meta["lot_id"] != lot:
            raise ValueError("Mismatched lot")
        if validate:
            validate(meta)
        moved = completed / png_path.name
        if (completed / sidecar.name).exists() or (moved.exists() and png_path.exists()):
            raise ValueError("Duplicate capture")
        if committed(table, meta):
            if not moved.exists() and not png_path.exists():
                raise ValueError("Missing committed image")
            print(f"[RECOVERY] Finishing archive of {lot}")
        else:
            if moved.exists() or not wait_for_file_stable(png_path):
                raise ValueError("Incomplete image")
            print(f"[OCR] Processing {lot}", flush=True)
            started = time.perf_counter()
            mark("ocr_start")
            try:
                data = extractor.read(png_path)
            finally:
                mark("ocr_end")
            print(f"[OCR] Extraction took {time.perf_counter() - started:.2f}s.")
            # Single writer. A partial CSV batch must never survive a crash.
            with protocol.replacement(table) as tmp:
                if table.exists():
                    shutil.copyfile(table, tmp)
                transform_and_save_data(data, png_path.name, meta, tmp)
    except PermissionError:
        # A sharing violation isn't a bad image. The next poll checks whether
        # the CSV already contains this lot before trying to append anything.
        raise
    except Exception as error:
        print(f"[FAILED] {lot}: {error}", flush=True)
        archive(files, root / "failed")
        mark("job_failed")
        return None
    archive(files, completed)
    mark("job_archived")
    return meta


OCR_STALL_SECONDS = 180  # A single blocked poll or inference, independent of scan length.


class Queue:
    """One synchronous consumer. Progress survives restarts in the original files."""
    def __init__(self, folder, extractor, service):
        self.folder, self.extractor, self.service = folder, extractor, service
        self.pending, self.completed, self.failed = folder / "pending", folder / "completed", folder / "failed"
        self.signal = folder / "ocr_complete.json"
        self.league = protocol.read(folder / "league.json")["league"]
        self.trace = None
        self.started = time.time()
        self.progress = time.monotonic()

    def poll(self):
        # List first, then read the counter. A just-published scan might already
        # have a sidecar by the time we check the directory.
        pending = sorted(self.pending.glob("scan_*"))
        listed = protocol.clock()
        state = protocol.read(self.folder / "run_state.json", {})
        scan = state.get("last_scan_id", -1)
        done = protocol.read(self.signal, {}).get("latest_complete_scan", -1)
        if type(scan) is not int or type(done) is not int or done > scan:
            raise ValueError("Invalid scan counter or OCR marker. Check the league folder.")
        prefix = f"scan_{scan:06d}_"
        for path in pending:
            if scan == done or not path.name.startswith(prefix):
                print(f"[STALE] Preserving {path.name} in failed")
                archive([path], self.failed)
        if scan == done:
            return

        if self.trace is None or self.trace.run["capture_id"] != state.get("capture_id"):
            self.trace = protocol.Timing(state, "laptop")
            self.seen = set()

        def visible(image, stamp):
            if image.stem not in self.seen:
                self.seen.add(image.stem)
                self.trace.mark("png_seen", image.stem, at=stamp)

        for image in pending:
            if image.name.startswith(prefix) and image.suffix == ".png":
                visible(image, listed)
        legacy = "service" not in state
        expected = (protocol.pairs(protocol.read(self.folder / "trade_config.json"))
                    if legacy else state["pairs"])
        lots = {f"{prefix}{i:03d}": pair for i, pair in enumerate(expected)}
        started = state.get("started", self.started)
        closed = (state.get("phase") in ("aborted", "finished") or
                  (time.time() - started >= 25 if legacy else protocol.orphaned(self.folder, state)))

        def validate(meta):
            if (type(meta["scan_id"]) is not int or meta["scan_id"] != scan
                    or meta["league"] != self.league
                    or lots.get(meta["lot_id"]) != [meta["currency_have"], meta["currency_want"]]):
                raise ValueError("Wrong league, scan or pair")
            stamp = datetime.strptime(meta["timestamp_utc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            if not legacy and (state["league"] != self.league or meta["session"] != state["session"]
                               or not int(started) <= stamp.timestamp() <= time.time() + protocol.PULSE_TTL):
                raise ValueError("Wrong capture session or time")

        # A closed capture cannot add more work. Re-list after the phase change.
        images = sorted(self.pending.glob(prefix + "*.png"))
        observed = protocol.clock()
        for image in images:
            visible(image, observed)
        for image in images:
            if image.with_suffix(".json").exists() or closed:
                process_screenshot_job(image, self.extractor, validate=validate, trace=self.trace)
                self.progress = time.monotonic()
        if not closed:
            return
        for path in sorted(self.pending.glob(prefix + "*")):
            if path.suffix == ".json" and (self.completed / path.with_suffix(".png").name).exists():
                process_screenshot_job(path.with_suffix(".png"), self.extractor, validate=validate, trace=self.trace)
                self.progress = time.monotonic()
            else:
                print(f"[INCOMPLETE] Preserving {path.name} in failed")
                archive([path], self.failed)

        count = sum(all((self.completed / (lot + ext)).is_file() for ext in (".png", ".json"))
                    for lot in lots)
        status = "incomplete"
        if count == len(lots) and count:
            status = ("complete" if state.get("phase") == "finished"
                      and state.get("service") == self.service else "recovered")
        self.trace.mark("signal_start")
        protocol.write(self.signal, dict(latest_complete_scan=scan, session=state.get("session"),
                       service=self.service, status=status, processed=count, expected=len(lots)))
        self.trace.mark("signal_published")
        self.trace.save(self.folder)
        self.trace = None
        print(f"[SIGNAL] Scan {scan} {status} ({count}/{len(lots)})", flush=True)


def run_service(queue):
    # Keep reporting while loading the fallback model. A hung reader eventually
    # loses readiness even if the pulse thread itself is still scheduled.
    stop = threading.Event()
    queue.progress = time.monotonic()
    blocked = False
    publishing = threading.Lock()

    def publish():
        with publishing:
            ready = not (blocked or stop.is_set()) and time.monotonic() - queue.progress < OCR_STALL_SECONDS
            try:
                protocol.write(queue.folder / "ocr_status.json",
                               dict(version=protocol.PROTOCOL, league=queue.league, at=time.time(),
                                    service=queue.service, ready=ready))
            except OSError as error:
                print(f"[HEARTBEAT] {error}", flush=True)

    def pulse():
        while not stop.wait(2):
            publish()

    worker = threading.Thread(target=pulse, daemon=True)
    worker.start()
    try:
        publish()
        print(f"--- SERVICE RUNNING (v{protocol.PROTOCOL}) | Ctrl+C to stop ---", flush=True)
        failures = 0
        while True:
            try:
                queue.poll()
            except PermissionError as exc:
                # Windows can deny a read during an atomic replace over SMB.
                # Re-list the queue rather than reusing a stale capture state.
                failures += 1
                if failures == 3:
                    blocked = True
                    publish()
                if failures in (1, 3) or failures % 15 == 0:
                    print(f"[RETRY] Check file access. Retrying automatically: {exc}", flush=True)
                time.sleep(.15 if failures < 3 else 2)
                continue
            queue.progress = time.monotonic()
            if failures:
                failures = 0
                blocked = False
                publish()
                print("[RECOVERY] Queue accessible again.", flush=True)
            time.sleep(0.5)
    finally:
        stop.set()
        worker.join()
        publish()


if __name__ == "__main__":
    import msvcrt

    cli = argparse.ArgumentParser()
    cli.add_argument("--digits-first", action="store_true", help="Try fixed-layout digits before DocStrange")
    args = cli.parse_args()
    print(f"--- Starting OCR Watchdog Service v{protocol.PROTOCOL} ---")
    base = Path(__file__).resolve().parent
    config = base / "trade_config.json"
    if not (base / "league.json").is_file() or not config.is_file():
        cli.error("Run the staged copy inside the laptop league folder.")
    for name in ("pending", "completed", "failed"):
        (base / name).mkdir(exist_ok=True)
    # A Windows byte lock is released even after a crash. Never infer ownership
    # from the presence of an old status or lock file.
    with (base / "ocr.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            cli.error("Cannot lock the OCR queue. Check for another running watchdog.")
        print(f"Monitoring {base / 'pending'} | {len(protocol.pairs(protocol.read(config)))} pairs")
        try:
            run_service(Queue(base, BookReader(args.digits_first), uuid4().hex))
        except KeyboardInterrupt:
            print("OCR stopped. Pending captures will be checked on startup.")
