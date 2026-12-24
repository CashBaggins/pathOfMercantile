"""Single-producer shadow sink for serialized paired-cells/v1 facts."""
from __future__ import annotations

from collections import deque
from dataclasses import replace
import json
from queue import Queue, Empty, Full
from threading import Event, Thread
from time import perf_counter_ns, time_ns

from partial_journal import Journal, MAX_INPUT, MAX_HEADER


class Consumer:
    """Ownership of bytes only. Never blocks the caller on OCR, storage or queue capacity."""

    def __init__(self, root, plan: bytes, *, mode, capacity=12):
        if not isinstance(plan, bytes) or len(plan) > MAX_HEADER or not 1 <= capacity <= 32:
            raise ValueError("invalid consumer bounds")
        self.root = root
        self.plan = plan
        self.mode = mode
        self.queue = Queue(capacity)
        self.stop = Event()
        self.ready = Event()
        self.pending_loss = self.dropped = self.submitted = self.peak = 0
        self.status = {"state": "starting", "committed": 0}
        self.worker = Thread(target=self._run, name="partial-wallet-shadow", daemon=True)
        self.worker.start()

    def offer(self, data: bytes, control=None, *, revised_plan=None):
        """Single submitting thread, also responsible for close. No callback into production."""
        if self.stop.is_set():
            return False
        self.submitted += 1
        try:
            if not isinstance(data, bytes) or len(data) > MAX_INPUT:
                raise ValueError("not a bounded paired payload")
            if control is not None:
                if len(control.totals) > 1024:
                    raise ValueError("oversize control")
                control = replace(control, totals=dict(control.totals))
            if revised_plan is not None and (
                not isinstance(revised_plan, bytes) or len(revised_plan) > MAX_INPUT
            ):
                raise ValueError("invalid replacement plan")
        except (TypeError, ValueError, AttributeError):
            self.pending_loss += 1
            self.dropped += 1
            return False
        return self._submit(data, control, revised_plan)

    def _submit(self, data, control=None, revised_plan=None):
        try:
            self.queue.put_nowait((data, control, self.pending_loss, perf_counter_ns(), revised_plan))
        except Full:
            self.pending_loss += 1
            self.dropped += 1
            return False
        self.peak = max(self.peak, self.queue.qsize())
        self.pending_loss = 0
        return True

    def _prepare(self, data, control, revision, lost):
        return data, control, revision

    def _notify(self):
        """Optional worker-side health output."""

    def _run(self):
        journal = None
        times = deque(maxlen=256)
        latencies = deque(maxlen=256)
        committed = 0
        try:
            journal = Journal(self.root, json.loads(self.plan), self.mode)
            self.status = {"state": "waiting", "committed": 0}
            self._notify()
            self.ready.set()
            while True:
                try:
                    job = self.queue.get(timeout=0.5)
                except Empty:
                    if not self.stop.is_set() or not self.queue.empty():
                        continue
                    if self.pending_loss:
                        journal.append(None, lost=self.pending_loss)
                    break
                if job is None:
                    if self.pending_loss:
                        journal.append(None, lost=self.pending_loss)
                    break
                data, control, lost, start, revision = job
                tick = perf_counter_ns()
                data, control, revision = self._prepare(data, control, revision, lost)
                if revision is not None:
                    journal.replan(json.loads(revision))
                r = journal.append(data, control, lost)
                end = perf_counter_ns()
                committed += 1
                times.append((end - tick) / 1e6)
                latencies.append((end - start) / 1e6)
                study = journal.study
                status = (
                    "needs plan"
                    if study.invalidated
                    else (
                        "gap"
                        if not r or r.kind == "gap"
                        else "unscored"
                        if control is None
                        else "running"
                    )
                )
                self.status = dict(
                    state=status,
                    revision=study.plan["revision"],
                    committed=committed,
                    last_commit_ms=time_ns() // 1_000_000,
                    payload_bytes=journal.total,
                    counts=dict(study.metrics.counts),
                    service_ms=tuple(times),
                    latency_ms=tuple(latencies),
                )
                self._notify()
                del data, job
        except Exception as exc:
            self.status = dict(self.status, state="failed", error=type(exc).__name__)
        else:
            self.status = dict(self.status, state="stopped", counts=dict(journal.study.metrics.counts))
        finally:
            self.stop.set()
            self.ready.set()
            if journal is not None:
                journal.close()
            self._notify()

    def health(self):
        return dict(
            self.status,
            submitted=self.submitted,
            dropped=self.dropped,
            peak=self.peak,
            queued=self.queue.qsize(),
            alive=self.worker.is_alive(),
        )

    def close(self, timeout=2.0):
        if not self.stop.is_set():
            self.stop.set()
            try:
                self.queue.put_nowait(None)
            except Full:
                pass
        self.worker.join(timeout)
        return not self.worker.is_alive()
