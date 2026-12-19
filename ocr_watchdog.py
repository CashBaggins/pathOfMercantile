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
from datetime import datetime
from pathlib import Path
import threading
from collections import defaultdict

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# --- 1. Define the directory structure ---
BASE_SCREENSHOT_DIR = Path("D:\\mercantile_processing") # Your laptop's path
if Path(__file__).with_name("league.json").is_file():
    BASE_SCREENSHOT_DIR = Path(__file__).resolve().parent
PENDING_DIR = BASE_SCREENSHOT_DIR / "pending"
COMPLETED_DIR = BASE_SCREENSHOT_DIR / "completed"
FAILED_DIR = BASE_SCREENSHOT_DIR / "failed"

# --- 2. Define global constants ---
MASTER_CSV_FILE = BASE_SCREENSHOT_DIR / "market_data.csv"
TRADE_CONFIG_FILE = BASE_SCREENSHOT_DIR / "trade_config.json"
OCR_COMPLETE_FILE = BASE_SCREENSHOT_DIR / "ocr_complete.json"

# --- 3. All Helper Functions (Unchanged) ---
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

def robust_move(src_path, dst_path, retries=5, delay=0.5):
    """Tries to move a file, retrying on locks."""
    for i in range(retries):
        try:
            shutil.move(src_path, dst_path)
            return True
        except (PermissionError, OSError) as e:
            if "being used by another process" in str(e) and i < retries - 1:
                print(f"   [RETRY] File '{os.path.basename(src_path)}' is locked. Retrying in {delay}s...")
                time.sleep(delay)
            else:
                print(f"   [FATAL MOVE ERROR] Could not move '{os.path.basename(src_path)}'. Error: {e}")
                raise e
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
            (FAILED_DIR / f"{Path(path).stem}.ocr.txt").write_text(text, encoding="utf-8")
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


def process_screenshot_job(png_path, extractor):
    """
    Core job. Returns scan_metadata on success, None on failure.
    """
    base_filename = os.path.basename(png_path)
    filename_no_ext = os.path.splitext(base_filename)[0]
    json_path = PENDING_DIR / f"{filename_no_ext}.json" # Use Pathlib

    completed_png_path = COMPLETED_DIR / base_filename
    completed_json_path = COMPLETED_DIR / f"{filename_no_ext}.json"
    failed_png_path = FAILED_DIR / base_filename
    failed_json_path = FAILED_DIR / f"{filename_no_ext}.json"

    scan_metadata = None
    try:
        if not wait_for_file_stable(png_path):
            raise Exception(f"PNG file {base_filename} never stabilized.")

        if not wait_for_file_stable(json_path):
            raise Exception(f"JSON file {json_path.name} never stabilized.")

        with open(json_path, 'r', encoding='utf-8') as f:
            scan_metadata = json.load(f)

        print(f"   Processing image: {base_filename}...")
        started = time.perf_counter()
        ocr_data = extractor.read(png_path)
        print(f"   [OCR] Extraction took {time.perf_counter() - started:.2f}s.")

        transform_and_save_data(ocr_data, base_filename, scan_metadata, MASTER_CSV_FILE)
        print(f"   Success! Data for '{base_filename}' appended to CSV.")

        robust_move(png_path, completed_png_path)
        robust_move(json_path, completed_json_path)

        return scan_metadata

    except Exception as e:
        print(f"\n[ERROR] Failed to process {base_filename}: {e}")
        try:
            if os.path.exists(png_path):
                robust_move(png_path, failed_png_path)
            if os.path.exists(json_path):
                robust_move(json_path, failed_json_path)
            print(f"   Moved {base_filename} and metadata to {FAILED_DIR}")
        except Exception as move_e:
            print(f"   CRITICAL: Failed to move {base_filename} to 'failed' dir after error. Error: {move_e}")

        return None

# --- NEW: Stateful Watchdog Handler with Timeout ---
class ScreenshotEventHandler(FileSystemEventHandler):
    """
    Watches PENDING_DIR, manages scan state, and includes a timeout.
    """
    def __init__(self, extractor):
        self.extractor = extractor
        self.config_path = TRADE_CONFIG_FILE
        self.config_checksum = None
        self.expected_pairs = set()
        self.scan_progress = defaultdict(set)
        self.lock = threading.Lock()

        # --- Variables for Timeout ---
        self.last_file_time = time.time() # Track time of last processed file
        self.latest_scan_id_processed = -1 # Highest scan_id seen so far
        self.last_signaled_scan_id = -1 # Highest scan_id we wrote a signal for
        # --- End Timeout Variables ---

        self.load_config()
        print("Event handler initialized (Stateful Mode with Timeout).")
        if not self.expected_pairs:
            print(f"[WARN] No trade pairs loaded from config. Check {self.config_path}.")
        else:
            print(f"Monitoring for {len(self.expected_pairs)} unique market pairs.")


    def load_config(self):
        """Checks if the trade config has changed and reloads if necessary."""
        try:
            mtime = os.path.getmtime(self.config_path)
            if mtime != self.config_checksum:
                print(f"[CONFIG] {self.config_path} has changed. Reloading...")
                with open(self.config_path, 'r') as f:
                    config = json.load(f)

                self.expected_pairs = self.build_expected_pairs(config)
                self.config_checksum = mtime
                # Keep scan_progress, config change might add/remove pairs for *future* scans
                # self.scan_progress.clear()
                print(f"[CONFIG] Now monitoring {len(self.expected_pairs)} pairs.")

        except FileNotFoundError:
            if self.expected_pairs:
                print(f"[ERROR] Could not find {self.config_path}. Using old config.")
        except Exception as e:
            print(f"[ERROR] Failed to reload {self.config_path}: {e}")

    def build_expected_pairs(self, config):
        """Builds the 'checklist' of pairs from the config."""
        pairs = set()
        try:
            for session in config['trade_sessions']:
                base = session['base_currency']
                for target in session['target_currencies']:
                    pair_key = tuple(sorted((base, target)))
                    pairs.add(pair_key)
            return pairs
        except Exception as e:
            print(f"[ERROR] Failed to parse trade_config: {e}")
            return set()

    def on_created(self, event):
        """Handles new file events."""
        if event.is_directory or not event.src_path.lower().endswith('.png'):
            return

        with self.lock:
            if not os.path.exists(event.src_path):
                return

            print(f"\n[WATCHDOG] New file detected: {os.path.basename(event.src_path)}")
            self.load_config()
            processed_metadata = process_screenshot_job(event.src_path, self.extractor)

            if processed_metadata:
                try:
                    scan_id = int(processed_metadata['scan_id'])
                    # --- Update latest scan and time ---
                    self.last_file_time = time.time()
                    self.latest_scan_id_processed = max(self.latest_scan_id_processed, scan_id)
                    # --- End Update ---

                    have = processed_metadata['currency_have']
                    want = processed_metadata['currency_want']
                    pair_key = tuple(sorted((have, want)))

                    if pair_key not in self.expected_pairs:
                        print(f"   [INFO] Processed pair ({have}, {want}) not in trade_config. Ignoring.")
                        return

                    self.scan_progress[scan_id].add(pair_key)
                    print(f"   [STATE] Scan {scan_id} progress: {len(self.scan_progress[scan_id])}/{len(self.expected_pairs)} pairs.")

                    self.check_if_scan_is_complete(scan_id)

                except (KeyError, ValueError, TypeError) as e:
                    print(f"   [ERROR] Invalid metadata for {os.path.basename(event.src_path)}: {e}")

    def check_if_scan_is_complete(self, scan_id):
        """Checks if the scan has all expected pairs."""
        if not self.expected_pairs:
            print("   [WARN] Cannot check scan completeness: no expected pairs loaded.")
            return

        current_pairs_for_scan = self.scan_progress.get(scan_id, set()) # Use get for safety

        if self.expected_pairs.issubset(current_pairs_for_scan):
            print(f"[SUCCESS] Scan {scan_id} is now complete! All {len(self.expected_pairs)} pairs processed.")
            # --- Check if we already signaled this one due to timeout ---
            if scan_id > self.last_signaled_scan_id:
                self.write_complete_signal(scan_id)
            else:
                 print(f"   [INFO] Scan {scan_id} already signaled due to timeout. No new signal sent.")

            # Clean up progress tracker (now safe to do outside lock, but keep here for atomicity)
            scans_to_delete = [s for s in self.scan_progress if s <= scan_id]
            for s in scans_to_delete:
                if s in self.scan_progress: # Check again
                    del self.scan_progress[s]
            print(f"   [STATE] Cleaned up progress for scan {scan_id} and older scans.")


    def write_complete_signal(self, scan_id):
        """Writes the 'go' signal file and updates state."""
        signal_data = {'latest_complete_scan': scan_id}
        try:
            with open(OCR_COMPLETE_FILE, 'w') as f:
                json.dump(signal_data, f, indent=4)
            print(f"   [SIGNAL] Wrote {OCR_COMPLETE_FILE} for scan {scan_id}.")
            # --- Remember we signaled for this ID ---
            self.last_signaled_scan_id = scan_id
        except Exception as e:
            print(f"   [CRITICAL] Failed to write {OCR_COMPLETE_FILE}: {e}")

    # --- NEW: Timeout Check Method ---
    def check_timeout(self, timeout_seconds=25):
        """Do not expire a partial scan while the GPU is busy or frames are queued."""
        if not self.lock.acquire(blocking=False):
            return
        try:
            scan = self.latest_scan_id_processed
            if scan <= self.last_signaled_scan_id or time.time() - self.last_file_time <= timeout_seconds:
                return
            if any(PENDING_DIR.glob(f"scan_{scan:06d}_*.png")):
                return
            print(f"[TIMEOUT] Incomplete scan {scan}. Signaling desktop for validation.")
            self.write_complete_signal(scan)
            for key in list(self.scan_progress):
                if key <= scan:
                    del self.scan_progress[key]
        finally:
            self.lock.release()


# --- Main execution ---
if __name__ == "__main__":
    """Main execution with timeout check."""
    cli = argparse.ArgumentParser()
    cli.add_argument("--digits-first", action="store_true", help="Try fixed-layout digits before DocStrange")
    args = cli.parse_args()
    print("--- Starting OCR Watchdog Service (HTML/JSON/Markdown, v7) ---")

    for dir_path in [PENDING_DIR, COMPLETED_DIR, FAILED_DIR]:
        os.makedirs(dir_path, exist_ok=True)

    if not os.path.exists(TRADE_CONFIG_FILE):
        print(f"[FATAL] {TRADE_CONFIG_FILE} not found!")
        exit(1)

    print(f"Monitoring:    {PENDING_DIR}")
    print(f"Master CSV:    {MASTER_CSV_FILE}")
    print(f"Config File:   {TRADE_CONFIG_FILE}")
    print(f"Signal File:   {OCR_COMPLETE_FILE}")

    local_extractor = BookReader(args.digits_first)

    event_handler = ScreenshotEventHandler(local_extractor)

    observer = Observer()
    observer.schedule(event_handler, PENDING_DIR, recursive=False)
    observer.start()

    print(f"\n{'='*40}\n--- SERVICE RUNNING (Stateful Mode w/ Timeout) ---")
    print(f"--- Press CTRL+C to stop. ---\n{'='*40}")

    try:
        # --- MODIFIED LOOP ---
        while True:
            # Check for timeout every second
            event_handler.check_timeout(timeout_seconds=25)
            time.sleep(1)
        # --- END MODIFIED LOOP ---
    except KeyboardInterrupt:
        print("\n--- Shutdown signal received. Waiting for observer to stop... ---")
        observer.stop()

    observer.join()
    print("--- Observer stopped. Service shut down. ---")
