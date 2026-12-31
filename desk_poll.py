"""Read-only desk snapshots. No Tk references, actions, retries or writes on the I/O thread."""
from dataclasses import dataclass
from datetime import datetime
from queue import Empty, SimpleQueue
from threading import Event, Thread
from typing import NamedTuple
import json
import os
import time

import scan_protocol as protocol
from ascan_settings import matches_run
from currency_status import STALE_SECONDS


def desktop_file(path, default=None):
    """Read one local JSON object without denying the publisher's atomic replace."""
    if os.name != "nt":
        return protocol.read(path, default)
    import ctypes
    import win32file as win

    try:
        # Python open() omits FILE_SHARE_DELETE. While Windows is replacing
        # this name, the open can fail or hold up the writer. Read one version
        # through a single read-only handle, even if its name changes.
        share = win.FILE_SHARE_READ | win.FILE_SHARE_WRITE | win.FILE_SHARE_DELETE
        handle = win.CreateFile(str(path), win.GENERIC_READ, share, None, win.OPEN_EXISTING, 0, None)
        try:
            data = win.ReadFile(handle, win.GetFileSize(handle))[1]
        finally:
            handle.Close()
    except win.error as exc:
        error = ctypes.WinError(exc.winerror)
        if isinstance(error, FileNotFoundError) and default is not None:
            return default
        raise error from exc
    obj = json.loads(data.decode("utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError("Expected a desktop snapshot")
    return obj


def processed(profile):
    number = desktop_file(profile / "live" / "last_processed.json", {}).get("last_processed_id", -1)
    if type(number) is not int:
        raise ValueError("Invalid analysis cursor")
    return number


def sizing_sample(reader, profile, path, scan):
    # The local cursor can wake the full reader. It never accepts a result.
    if reader:
        reader.stage("analysis cursor")
        try:
            if processed(profile) >= scan:
                return True, None
        except (OSError, ValueError):
            # Only a wake-up hint here. The full poll reports a broken
            # cursor and blocks actions independently of these counters.
            pass
        reader.stage("sizing progress")
    raw = desktop_file(path, {})
    if not raw:
        return False, None  # Expected while the watcher verifies the books.
    route, total, sizes = (raw.get(k) for k in ("route", "total", "sizes"))
    if (not all(type(n) is int for n in (route, total, sizes))
            or not 1 <= route <= total or sizes < 0):
        raise ValueError("Incomplete progress")
    return False, (route, total, sizes)


class _Discard(Exception):
    """Stopped between operations. This is not a timeout reported by Windows."""


class Reply(NamedTuple):
    """Both desktop readers use this envelope. An error is never a snapshot."""
    started: float
    value: object | None
    error: tuple[str, int | None] | None
    phase: str


class Reader:
    """One serial daemon per independent source. Only the UI submits and consumes.

    While a read is outstanding, even a completed but unconsumed one, the
    channel accepts no more work. A blocked OS open cannot delay Tk shutdown.
    """
    def __init__(self, name, read, *, dated=False):
        # Only historical display projections carry their own evidence time.
        # Actionable desk reads always retain the original deadline.
        self.dated = dated
        self.name = name
        self.read = read
        self.closed = Event()
        self.jobs = SimpleQueue()
        self.answers = SimpleQueue()
        self.thread = self.started = None
        self.generation = 0
        self._job = None
        self.phase = "idle"
        self.slowest = None
        self.since = time.monotonic()

    def request(self, *args):
        if self.closed.is_set() or self.started is not None:
            return False
        if self.thread is None:
            self.thread = Thread(target=self._run, name=self.name, daemon=True)
            self.thread.start()
        self.started = time.monotonic()
        self.jobs.put((self.generation, self.started, args))
        return True

    def _run(self):
        while (job := self.jobs.get()) is not None:
            if self.closed.is_set():
                break
            generation, started, args = job
            self.slowest = None
            self.since = started
            self._job = generation, started
            try:
                value = self.read(self, *args)
                error = None
            except _Discard:
                value, error = None, ("Superseded" if generation != self.generation else "Late", None)
            except Exception as exc:
                # Do not hold a traceback, paths or file contents.
                value = None
                error = (type(exc).__name__, getattr(exc, "winerror", None) or getattr(exc, "errno", None))
            finished = time.monotonic()
            if self.closed.is_set():
                break
            self._job = None
            self.stage(self.phase)
            if not self.dated and finished - started >= STALE_SECONDS:
                # Bound this to one line per slow read. No paths, payloads or credentials.
                elapsed, phase = self.slowest
                try:
                    print(f"[{self.name}] {finished-started:.2f}s total, {phase} {elapsed:.2f}s, "
                          f"result={error or 'late'}", flush=True)
                except (OSError, ValueError):
                    pass  # A closed diagnostic stream must not strand the reader.
            self.answers.put((generation, started, value, error, self.phase))
            del value, args, job

    def stage(self, phase):
        now = time.monotonic()
        # An OS open cannot be interrupted. Once back, avoid doing more
        # network work for a request we already know cannot be delivered.
        if self._job:
            generation, started = self._job
            if generation != self.generation or (not self.dated and now - started >= STALE_SECONDS):
                raise _Discard
        elapsed = now - self.since
        if not self.slowest or elapsed > self.slowest[0]:
            self.slowest = elapsed, self.phase
        self.phase, self.since = phase, now

    def take(self) -> Reply | None:
        try:
            generation, started, value, error, phase = self.answers.get_nowait()
        except Empty:
            return None
        self.started = None
        if self.closed.is_set() or generation != self.generation:
            return None
        if not self.dated and time.monotonic() - started >= STALE_SECONDS:
            return Reply(started, None, error or ("Late", None), phase)
        return Reply(started, value, error, phase)

    def invalidate(self):
        self.generation += 1

    def close(self):
        if not self.closed.is_set():
            self.closed.set()
            self.invalidate()
            self.jobs.put(None)


@dataclass(frozen=True)
class Inputs:
    state: dict
    done: dict
    config: dict
    block: str = ""
    processed: int = 0
    captured: int = 0


def desk_inputs(profile, shared, state, reader=None):
    def phase(name):
        if reader:
            reader.stage(name)

    phase("checklist")
    config = protocol.read(shared / "trade_config.json")
    if reader and not isinstance(config.get("trade_sessions"), list):
        raise ValueError("Incomplete checklist")
    phase("completion")
    done = protocol.read(shared / "ocr_complete.json", {})
    number = state.get("last_scan_id", -1)
    completed = done.get("latest_complete_scan", -1)
    if reader and (type(completed) is not int or completed > number
                   or (done and "latest_complete_scan" not in done)):
        raise ValueError("Inconsistent scan counters")
    complete = completed == number
    if complete and number >= 0 and any(
        k in done and k in state and done[k] != state[k] for k in ("session", "capture_id")
    ):
        raise ValueError("Mismatched completion")
    phase("watchdog")
    block = ""
    try:
        protocol.service_id(shared, protocol.read(profile / "league.json")["league"])
    except protocol.Offline:
        block = "OCR offline  ·  Check laptop watchdog"
    phase("queue")
    processed = captured = 0
    if complete and not block:
        # glob silently suppresses network errors, which can look like an empty queue.
        try:
            with os.scandir(shared / "pending") as pending:
                if any(p.name.lower().startswith("scan_") for p in pending):
                    block = "Check pending laptop captures"
        except FileNotFoundError:
            # Before the first run the queue directory may not exist yet.
            if number >= 0:
                block = "Check shared queue"
    elif not complete:
        prefix = f"scan_{number:06d}_*.png"
        processed = len(list((shared / "completed").glob(prefix)))
        captured = processed + sum(len(list((shared / d).glob(prefix))) for d in ("pending", "failed"))
    return Inputs(state, done, config, block, processed, captured)


@dataclass(frozen=True)
class Snapshot:
    state: dict
    alert: dict
    inputs: Inputs | None
    at: tuple


def sample(reader, profile, shared, alert_path, paired, planned):
    reader.stage("run")
    state_path = shared / "run_state.json"
    state = protocol.read(state_path, {}) if paired else {}
    if planned and state and type(state.get("last_scan_id")) is not int:
        raise ValueError("Incomplete run identity")
    reader.stage("alert")
    alert = protocol.read(alert_path, {})
    at = protocol.clock()
    inputs = desk_inputs(profile, shared, state, reader) if planned else None
    # Reuse the two run reads formerly split between alert and desk callbacks.
    if planned:
        reader.stage("run")
        if protocol.read(state_path, {}) != state:
            reader.stage("run transition")
            raise ValueError("Run changed during read")
    return Snapshot(state, alert, inputs, at)


class Cursor:
    """Remember the newest accepted identity even while disconnected or dismissed."""
    def __init__(self):
        self.number = self.minimum = -1
        self.run = self.alert = None
        self.terminal = None

    def accept(self, packet, session):
        state, record = packet.state, packet.alert
        number = state.get("last_scan_id", -1)
        run = tuple(state.get(k) for k in ("session", "capture_id", "started", "service"))
        if type(number) is not int or number < max(self.number, self.minimum) or (
                self.run and number == self.number and self.run != run):
            raise ValueError("Obsolete run")
        # Legacy counters can predate capture IDs. Never bind a partial
        # modern identity to its number and reject the later complete file.
        modern = state.get("session") == session or ("capture_id" in state and "phase" in state)
        if packet.inputs and number >= 0 and modern and (
                not all(state.get(k) for k in ("session", "capture_id", "service"))
                or state.get("phase") not in ("capturing", "finished", "aborted")):
            raise ValueError("Incomplete desk run")
        if number > self.number:
            self.number, self.run, self.alert = number, run, None
            self.terminal = None
        if self.terminal and state.get("phase") != self.terminal:
            raise ValueError("Conflicting capture phase")
        if state.get("phase") in ("finished", "aborted"):
            self.terminal = state["phase"]
        if not matches_run(record, state, session):
            if self.alert:
                raise ValueError("Missing current result")
            return {}
        if state.get("phase") == "capturing":
            return {}
        if record.get("best_loop") and packet.inputs:
            done = packet.inputs.done
            if (state.get("phase") != "finished" or done.get("latest_complete_scan") != number
                    or done.get("status") != "complete" or done.get("session") != session
                    or done.get("service") != state.get("service")):
                raise ValueError("Unconfirmed result")
        plan = record.get("plan", {})
        if (not isinstance(plan, dict) or not isinstance(plan.get("candidates", []), list)
                or ("previous" in plan and plan["previous"] != number - 1)
                or (record.get("best_loop") is not None and not isinstance(record["best_loop"], dict))
                or (packet.inputs and (type(record.get("profitable")) is not bool
                    or record["profitable"] != bool(record.get("best_loop"))))):
            raise ValueError("Incomplete or inconsistent result")
        if not isinstance(record.get("timestamp"), str) or not record["timestamp"]:
            raise ValueError("Unstamped result")
        issued = datetime.fromisoformat(record["timestamp"])
        if self.alert and self.alert != record:
            before = datetime.fromisoformat(self.alert["timestamp"])
            if issued <= before:
                raise ValueError("Superseded alert")
        self.alert = record
        return record
