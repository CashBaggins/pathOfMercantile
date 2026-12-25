"""Read-only discovery estimates and original-choice comparisons for the desk.

One PreviewService per desk session. Poll with current run_state and alert
dicts, including during capture, and close on exit. No filesystem access,
process startup or joins on the polling thread. The supervisor owns one
disposable child. The final watcher never calls or waits for this service.

Discovery requires capture_id and service on each new completed sidecar.
In-flight books use the original ordinal even when selectors leave gaps.
Shelf rows compare the saved discovery to the verified focused snapshot at
result_timestamp. Any manual recheck must bind the original saved candidate
through the planner. Neither displayed terms nor this payload authorize it.
"""
from copy import deepcopy
import multiprocessing as mp
from pathlib import Path
from threading import Event, Lock, Thread


def choice_key(candidate):
    """Ordered shape and objective persist when the fresh size changes."""
    return (
        tuple(candidate["route"]),
        tuple(map(tuple, candidate["legs"])),
        candidate.get("funding", 0),
        candidate.get("preference", "efficiency"),
    )


def reassess(original, result, rows, inputs, coverage):
    """Offline API. Supply the verified frame of the focused scan only."""
    from preview_engine import reassess as evaluate

    return evaluate(original, result, rows, inputs, coverage)


def _context(session, state, record):
    if (
        not session
        or not state
        or state.get("session") != session
        or type(state.get("last_scan_id")) is not int
        or not all(state.get(k) for k in ("league", "capture_id", "service"))
    ):
        return None
    if state.get("phase") == "capturing":
        if record and record.get("session") == session and record.get("scan_id") == state["last_scan_id"]:
            return None  # the terminal alert already won the race
        return state, None
    if (
        state.get("phase") == "finished"
        and record
        and record.get("timestamp")
        and record.get("session") == session
        and record.get("scan_id") == state["last_scan_id"]
        and (record.get("plan") or {}).get("mode") == "refresh"
        and not record["plan"].get("option")  # This check belongs to no ranked index.
        and not record.get("problem")
        and not record.get("waiting_balance")
    ):
        return state, record["timestamp"]
    return None


def _child(pipe, profile, shared, state, timestamp):
    from preview_worker import serve

    with pipe:
        serve(pipe, profile, shared, state, timestamp)


class PreviewService:
    """Latest context wins, including cancellations and A → B → A changes."""

    def __init__(self, profile, shared, session):
        self._profile, self._shared = Path(profile), Path(shared)
        self._session = session
        self._lock = Lock()
        self._changed = Event()
        self._closed = False
        self._context = self._value = None
        self._epoch = self._generation = 0
        self._thread = Thread(target=self._supervise, name="preview-supervisor", daemon=True)
        self._thread.start()

    def poll(self, state, record=None):
        """Return a detached snapshot or None (clear). Generation orders updates.

        Discovery items are the current top choices. Shelf items retain their
        original indexes and objective. Only supported rows carry a newly sized
        candidate. Missing rows name the additional dependencies, unsupported
        rows have complete evidence but no qualifying size on this check.
        """
        context = _context(self._session, state, record)
        with self._lock:
            if self._closed:
                return None
            if context != self._context:
                self._context = deepcopy(context)
                self._epoch += 1
                self._value = None
                self._changed.set()
            value = self._value
        return deepcopy(value)

    def close(self):
        with self._lock:
            self._closed = True
            self._value = self._context = None
            self._changed.set()

    def _publish(self, epoch, value):
        with self._lock:
            if not self._closed and self._epoch == epoch:
                self._generation += 1
                self._value = dict(value, generation=self._generation) if value else None

    def _supervise(self):
        while self._changed.wait():
            with self._lock:
                self._changed.clear()
                if self._closed:
                    return
                epoch, context = self._epoch, self._context
            if context:
                try:
                    self._run(epoch, context)
                except (OSError, EOFError, ValueError, RuntimeError, ImportError, AssertionError):
                    # Optional advice must never affect the real result.
                    self._publish(epoch, None)

    def _run(self, epoch, context):
        spawn = mp.get_context("spawn")
        receiving, sending = spawn.Pipe(duplex=False)
        with receiving, sending:
            process = spawn.Process(
                target=_child,
                daemon=True,
                name="scan-preview",
                args=(sending, self._profile, self._shared, *context),
            )
            process.start()
            sending.close()
            try:
                while not self._changed.is_set():
                    if receiving.poll(0.1):
                        data = receiving.recv()
                        if data == "done":  # a fixed, historical shelf or no eligible work
                            return
                        self._publish(epoch, data)
            finally:
                # Only this service's child. Never wait for a network read or
                # old scoring call on the GUI, capture or final-analysis thread.
                if process.is_alive():
                    process.terminate()
                process.join()
                process.close()
