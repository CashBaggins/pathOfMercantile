"""File contract shared by desktop capture, analysis and laptop OCR. Standard library only."""
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

PROTOCOL = 9
EXIT_PREFLIGHT = 22
EXIT_CANCELLED = 23
PULSE_TTL = 10
QUOTE_TTL = 120
CAPTURE_PULSE_INTERVAL = 5
ORPHAN_GRACE = 180  # Silence from the capture process, never total scan time.
OFFLINE = "Start laptop OCR, check both clocks and retry."
PENDING = "Previous scan pending. Check laptop OCR."


# Diagnostics only. No trace file participates in readiness or verification.
def clock():
    return time.monotonic_ns(), time.time_ns()


class Timing:
    def __init__(self, state, role):
        self.run = {k: state.get(k) for k in ("league", "session", "last_scan_id", "capture_id", "service")}
        self.role = role
        self.events = []

    def mark(self, event, lot=None, *, at=None):
        # Bound repeated failures even if a file remains locked indefinitely.
        if len(self.events) < 4096:
            mono, utc = at or clock()
            self.events.append(dict(event=event, lot=lot, mono_ns=mono, utc_ns=utc))

    def save(self, folder):
        """One local write after publication. A truncated file is ignored by the offline reader."""
        if not self.events or not self.run.get("capture_id"):
            return
        try:
            root = Path(folder) / "timing"
            root.mkdir(parents=True, exist_ok=True)
            dest = root / f"{self.role}-{uuid4().hex}.json"
            with dest.open("x", encoding="utf-8") as file:
                json.dump(dict(run=self.run, role=self.role, events=self.events), file)
        except (OSError, ValueError, TypeError) as exc:
            print(f"[TIMING] Could not save {self.role} timings: {exc}")


_local = threading.local()


def mark(event, lot=None):
    trace = getattr(_local, "trace", None)
    if trace is not None:
        trace.mark(event, lot)


@contextmanager
def timed(folder, state, role):
    previous = getattr(_local, "trace", None)
    trace = _local.trace = Timing(state, role)
    try:
        yield trace
    finally:
        _local.trace = previous
        if folder:
            trace.save(folder)


class Offline(ValueError):
    exit_code = 20


class Pending(ValueError):
    exit_code = 21


def read(path, default=None):
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if default is None:
            raise
        return default
    if not isinstance(obj, dict):
        raise ValueError(f"Invalid {path.name}")
    return obj


@contextmanager
def replacement(path):
    """Close before replace (Windows). A crash leaves the old file or a complete new one."""
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as f:
        tmp = Path(f.name)
    try:
        yield tmp
        # A concurrent Windows reader can briefly deny delete sharing.
        for attempt in range(6):
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(.05)
    finally:
        tmp.unlink(missing_ok=True)


def write(path, data):
    with replacement(path) as tmp:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")


def pairs(config):
    return [[s["base_currency"], want] for s in config["trade_sessions"]
            for want in s["target_currencies"]]


def service_id(shared, league, now=None):
    try:
        pulse = read(shared / "ocr_status.json")
        age = (time.time() if now is None else now) - pulse["at"]
        if (pulse["version"] == PROTOCOL and pulse["league"] == league
                and pulse["ready"] is True and -2 <= age <= PULSE_TTL
                and isinstance(pulse["service"], str) and pulse["service"]):
            return pulse["service"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise Offline(OFFLINE)


def ready(shared, league):
    service = service_id(shared, league)
    state = read(shared / "run_state.json", {})
    done = read(shared / "ocr_complete.json", {})
    if (state.get("last_scan_id", -1) != done.get("latest_complete_scan", -1)
            or any((shared / "pending").glob("scan_*"))):
        raise Pending(PENDING)
    return service


def orphaned(shared, state):
    """A finished desktop may still have a long, healthy OCR backlog."""
    if state.get("phase") in ("finished", "aborted"):
        return False
    last = state["started"]
    now = time.time()
    if state.get("capture_id"):
        pulse = read(shared / "capture_status.json", {})
        stamp = pulse.get("at")
        if (pulse.get("capture_id") == state["capture_id"]
                and type(stamp) in (float, int) and last <= stamp <= now + PULSE_TTL):
            last = stamp
    return now - last >= ORPHAN_GRACE


def _keep_alive(shared, capture_id, stop):
    # Resume checks run_state for exact equality. A separate pulse can never
    # overwrite the terminal phase or change the original capture timestamp.
    while not stop.wait(CAPTURE_PULSE_INTERVAL):
        try:
            write(shared / "capture_status.json", dict(capture_id=capture_id, at=time.time()))
        except OSError as exc:
            print(f"[CAPTURE] Could not refresh scanner heartbeat. Retrying. {exc}", flush=True)


@contextmanager
def capture(shared, scan_id, session, config, league, *, local=None, expected=None):
    """Publish intent before any game input, including a scan with zero frames."""
    service = ready(shared, league)
    path = shared / "run_state.json"
    prior = read(path, {})
    if expected and (prior != expected or service != expected["service"]):
        raise ValueError("Early recheck superseded.")
    if prior.get("last_scan_id", -1) != scan_id - 1:
        raise Pending(PENDING)
    state = dict(last_scan_id=scan_id, session=session, league=league, service=service,
                 started=time.time(), pairs=pairs(config), trade_limits=config.get("trade_limits"),
                 phase="capturing", capture_id=uuid4().hex)
    stop = threading.Event()
    worker = threading.Thread(target=_keep_alive, args=(shared, state["capture_id"], stop), daemon=True)
    with timed(local, state, "capture"):
        write(path, state)
        mark("capture_started")
        try:
            worker.start()
            yield state
        except BaseException:
            state["phase"] = "aborted"
            raise
        else:
            state["phase"] = "finished"
        finally:
            stop.set()
            if worker.is_alive():
                worker.join(timeout=1)
            latest = read(path)
            if (latest.get("last_scan_id") == scan_id and latest.get("capture_id") == state["capture_id"]):
                write(path, state)
                mark(state["phase"])


def verify_result(shared, state, config, league):
    """A terminal signal can be a failure or archive-only recovery."""
    done = read(shared / "ocr_complete.json")
    if (state.get("phase") != "finished" or state.get("league") != league
            or done.get("latest_complete_scan") != state["last_scan_id"]
            or done.get("session") != state["session"] or done.get("status") != "complete"
            or done.get("service") != state.get("service")):
        raise ValueError("Incomplete or recovered OCR. Check laptop output and run a new scan.")
    if state.get("service") != service_id(shared, league):
        raise ValueError("OCR restarted. Run a new scan.")
    if done.get("processed") != len(pairs(config)) or done.get("expected") != done.get("processed"):
        raise ValueError("Incomplete OCR. Check laptop output and run a new scan.")
    if state.get("pairs") != pairs(config) or state.get("trade_limits") != config.get("trade_limits"):
        raise ValueError("Checklist or limits changed. Run a new scan.")
