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

import scan_protocol as protocol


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


def _child(pipe, profile, shared, state, timestamp, *, events=False):
    # Windows imports the current module for each new child. A still-running
    # older desk only understands snapshots, None and "done".
    with pipe:
        try:
            from preview_worker import serve
            serve(pipe, profile, shared, state, timestamp, events=events)
        except Exception as exc:
            # EOF alone can lose a traceback when the supervisor reaps the child.
            pipe.send(("failed", type(exc).__name__) if events else None)


class _ChildError(RuntimeError):
    pass


class PreviewService:
    """Latest context wins, including cancellations and A → B → A changes."""

    def __init__(self, profile, shared, session):
        self._profile, self._shared = Path(profile), Path(shared)
        self._session = session
        self._lock = Lock()
        self._changed = Event()
        self._closed = False
        self.changed = False
        self._context = self._value = None
        self._epoch = self._generation = self._permit = 0
        self._trace = self._retried = None
        self.reason = ""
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
                self._mark("disarmed", dict(reason="run changed"))
                self._context = deepcopy(context)
                self._epoch += 1
                self._permit += 1
                self.reason = ""
                self._value = None
                self._changed.set()
            self.changed = False
            value = self._value
        return deepcopy(value)

    def close(self):
        with self._lock:
            self._closed = True
            self._value = self._context = None
            self._changed.set()

    def _mark(self, event, data, at=None):
        # Already under _lock. Use the worker's clock for worker events.
        trace = self._trace
        if trace:
            count = len(trace.events)
            trace.mark(event, at=at)
            if len(trace.events) > count:
                trace.events[-1].update(data)

    def note(self, event, value=None, **data):
        with self._lock:
            if value:
                if not self._trace or value["capture_id"] != self._trace.run["capture_id"]:
                    return
                data.update(revision=value["revision"], generation=value["generation"])
            self._mark(event, data)

    def current(self, value):
        """A repaint can reorder rows. A revocation, even briefly, ends a key's authority."""
        with self._lock:
            return bool(self._value and not self.reason and value.get("permit") == self._permit
                        and not value.get("waiting") and not self._closed
                        and value.get("capture_id") == self._value.get("capture_id"))

    def _hold(self, reason):
        if self.reason == reason:
            return
        self._permit += 1
        self.changed = True
        self.reason = reason
        self._mark("disarmed", dict(reason=reason))
        if self._value:
            self._generation += 1
            self._value = dict(self._value, waiting=reason, generation=self._generation)

    def _publish(self, epoch, value):
        with self._lock:
            if self._closed or self._epoch != epoch:
                return
            if isinstance(value, tuple):
                if value[0] == "timing":
                    self._mark(*value[1:])
                elif value[0] == "hold":
                    self._hold(value[1])
                return
            self.changed = True
            self._generation += 1
            self.reason = ""
            if not value or not value.get("items"):
                self._permit += 1
                self._mark("cleared", dict(reason="no candidates" if value else "rejected"))
            else:
                self._mark("received", dict(revision=value.get("revision"), rows=len(value["items"]),
                                            generation=self._generation))
            self._value = dict(value, generation=self._generation, permit=self._permit) if value else None

    def _supervise(self):
        while self._changed.wait():
            with self._lock:
                self._changed.clear()
                if self._closed:
                    return
                epoch, context = self._epoch, self._context
                if not context:
                    continue
                state, timestamp = context
                if not timestamp and state.get("pairs"):
                    self._trace = protocol.Timing(state, "preview")
                    self._mark("worker_start", {})
            while True:
                try:
                    self._run(epoch, context)
                    break
                except (OSError, EOFError, ValueError, RuntimeError, ImportError, AssertionError) as exc:
                    with self._lock:
                        if self._epoch != epoch or self._closed:
                            break
                        failure = str(exc) if isinstance(exc, _ChildError) else type(exc).__name__
                        retry = not timestamp and self._retried != state["capture_id"]
                        self._mark("worker_failed", dict(error=failure, retry=retry))
                        if not timestamp:
                            self._hold("Restoring preview" if retry else "Preview unavailable")
                        if retry:
                            self._retried = state["capture_id"]
                            self._epoch += 1
                            epoch = self._epoch
                    print(f"[PREVIEW] Scan {state['last_scan_id']} worker {failure}, retry={retry}", flush=True)
                    if not retry or self._changed.is_set():
                        break
            with self._lock:
                trace, self._trace = self._trace, None
            if trace and len(trace.events) > 1:
                trace.mark("worker_end")
                trace.save(self._profile / "live")  # Supervisor only, once after capture.

    def _run(self, epoch, context):
        spawn = mp.get_context("spawn")
        receiving, sending = spawn.Pipe(duplex=False)
        with receiving, sending:
            process = spawn.Process(
                target=_child,
                daemon=True,
                name="scan-preview",
                args=(sending, self._profile, self._shared, *context),
                kwargs={"events": True},
            )
            process.start()
            sending.close()
            try:
                while not self._changed.is_set():
                    if receiving.poll(0.1):
                        data = receiving.recv()
                        if data == "done":  # a fixed, historical shelf or no eligible work
                            return
                        if isinstance(data, tuple) and data[0] == "failed":
                            raise _ChildError(data[1])
                        self._publish(epoch, data)
            finally:
                # Only this service's child. Never wait for a network read or
                # old scoring call on the GUI, capture or final-analysis thread.
                if process.is_alive():
                    process.terminate()
                process.join()
                process.close()
