"""Exchange observations in the merchant child. No window, input or journal APIs."""
from concurrent.futures import Future
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
import sqlite3
import queue
import threading
import time

from execution_capture import Sampler
from .archive import (
    Store,
    ImageUnavailable,
    capture_folder,
    failure,
    recognize,
    spool_path,
)
from order_notice import Admissions
from .pending import Pending
from .reader import Reader
from .pressure import Pressure

LOG = logging.getLogger(__name__)


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class GuardedSampler(Sampler):
    """Retain each cause during a single gap, including a failed return visit."""

    def _gap(self, at, why):
        super()._gap(at, why)
        self.gap.setdefault("causes", {})[why] = at
        self.latest_reason = why


class Observer:
    """Desktop.tick samples. One recognizer and one ordered durable writer."""

    def __init__(self, profile, session, metrics, *, adaptive=True):
        self.profile, self.session, self.metrics = profile, session, metrics
        self.pack = capture_folder(profile) / "controls.npz"
        self.sampler = GuardedSampler(capacity=3, interval=0.25, heartbeat=0.25)
        self.sampler.out = Admissions(self.sampler.out.maxsize, profile, session)
        self.stop = threading.Event()
        self.writer_exited = Future()
        self.worker = threading.Thread(
            target=self._run, name="order-observer", daemon=True
        )
        self.adaptive = adaptive
        self.trigger = threading.Event()
        self.until = self.cooldown = 0
        self.last_signature = None
        self.last_terms = None
        self.edit_trigger = threading.Event()
        self.ready = self.active = False
        self.fault = None
        self.last_attempt = self.last_sample = None
        self.last_decode = self.last_failure = None
        self.last_probe = 0
        self.attempts = self.accepted = self.refused = self.consecutive = self.drops = 0
        self.failures = {}
        self.high_water = self.saved = self.decoded = self.failed = self.bursts = 0
        self.detected = self.partial = self.unresolved = self.empty = 0
        self.last_good_panel = None
        self.recovered = 0
        self.retained, self.evicted = {}, {}
        self.written = 0
        self.calibration = None
        self.done = False
        self.editor = None
        self.editor_error = None
        self.pressure = Pressure()
        self.pending = Pending()
        self.recognized = self.retries = 0
        self.last_recognition = self.retrying = None
        self.decoder = threading.Thread(
            target=self._recognize, name="order-reader", daemon=True
        )

    def start(self):
        if not self.pack.is_file():
            self.fault = "missing private controls"
            LOG.warning("Order observer missing private controls")
            return
        self.worker.start()

    def health(self):
        backlog = self.pending.status()
        if self.fault:
            status = "failed"
        elif self.pressure.shutdown and not self.done:
            status = "unfinished"
        elif not self.ready:
            status = "starting"
        elif not self.attempts:
            status = "waiting_for_exchange"
        elif not self.accepted:
            status = "gaps_only"
        elif self.consecutive or self.failed:
            status = "degraded"
        elif self.active and time.monotonic() - self.last_probe > 2:
            status = "stalled"
        elif self.retrying or backlog["oldest_ms"] > 500 or not self.decoded:
            status = "pending"
        elif self.unresolved == self.decoded and not self.detected:
            status = "unresolved"
        else:
            status = "observing" if self.active else "away"
        return dict(
            status=status,
            session=self.session,
            fault=self.fault,
            calibration=self.calibration,
            active=self.active,
            finished=self.done,
            attempts=self.attempts,
            accepted=self.accepted,
            refused=self.refused,
            drops=self.drops,
            consecutive_failures=self.consecutive,
            failures=self.failures.copy(),
            bursts=self.bursts,
            queued=self.sampler.out.qsize(),
            high_water=self.high_water,
            saved=self.saved,
            decoded=self.decoded,
            decode_errors=self.failed,
            recovered=self.recovered,
            cards=self.detected,
            partial=self.partial,
            empty=self.empty,
            unresolved=self.unresolved,
            last_attempt=self.last_attempt,
            last_sample=self.last_sample,
            last_decode=self.last_decode,
            last_failure=self.last_failure,
            last_resolved_grid=self.last_good_panel,
            retained_bytes=self.retained,
            written_bytes=self.written,
            expired=self.evicted,
            persistence=dict(
                backlog,
                recognized=self.recognized,
                last_recognition=self.last_recognition,
                retries=self.retries,
                retrying=self.retrying,
                decoder_alive=self.decoder.is_alive(),
                volatile=max(0, self.accepted - self.saved),
            ),
            pressure=self.pressure.snapshot(self),
            editor=self.editor.health()
            if self.editor
            else dict(state="unavailable", fault=self.editor_error),
        )

    def _editor(self, method, *args):
        # Optional comparison evidence must never interrupt card persistence.
        if self.editor is None:
            return
        try:
            getattr(self.editor, method)(*args)
        except Exception as exc:
            self.editor_error = type(exc).__name__
            self.editor = None
            LOG.warning("Editor observation paused (%s)", self.editor_error)

    def _retry(self, operation, *args):
        delay = 0.05
        while True:
            try:
                result = operation(*args)
            except sqlite3.OperationalError as exc:
                # Only retry rolled-back lock conflicts. An unknown commit outcome
                # must stop the writer, never insert a second observation.
                code = getattr(exc, "sqlite_errorcode", 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                self.retrying = exc.sqlite_errorname
                self.retries += 1
                time.sleep(delay)
                delay = min(0.5, delay * 2)
            else:
                self.retrying = None
                return result

    def _run(self):
        stage = "controls"
        try:
            start = utc()
            self.reader = Reader(self.pack)
            self.calibration = self.reader.calibration
            # Recovery and startup commits can stall too. Never share the live
            # reader's mutable previous-panel cache with a historical replay.
            self.decoder.start()
            stage = "archive"
            with closing(self._retry(Store, spool_path(self.profile))) as store:
                stage = "recovery"
                if store.db.execute(
                    "SELECT 1 FROM events WHERE body IS NULL LIMIT 1"
                ).fetchone():
                    self.recovered, self.failed = self._retry(
                        store.recover, Reader(self.pack)
                    )
                self.retained = store.used.copy()
                prev = store.db.execute(
                    "SELECT at FROM events ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                self.pressure.gap_seq = self._retry(
                    store.gap,
                    self.session,
                    prev[0] if prev else start,
                    start,
                    "observer_start",
                )
                store.pressure = self.pressure
                self.ready = True
                stage = "storage"
                while (job := self.pending.head()) is not None:
                    self._commit(store, job)
                    del job
                if self.fault:
                    return
                gap = self.sampler.close_gap()
                if gap:
                    self.pressure.gap_seq = self._retry(
                        lambda: store.gap(self.session, **gap)
                    )
                self.pressure.gap_seq = self._retry(
                    store.gap,
                    self.session,
                    gap["stop"] if gap else self.last_sample or start,
                    utc(),
                    "observer_stop",
                )
            self.active = False
            self.done = True
        except Exception as exc:
            self.fault = stage + ": " + type(exc).__name__
            self.stop.set()
            self.pending.end(abort=True)
            LOG.warning("Order evidence stopped (%s)", self.fault)
        finally:
            # Release any deferred owner only after the SQLite connection closes.
            self.writer_exited.set_result(None)

    def _recognize(self):
        try:
            try:
                from .editor_feed import Latest

                self.editor = Latest(self.profile, self.session)
                self._editor("open")
            except Exception as exc:
                self.editor_error = type(exc).__name__
            while (
                not self.stop.is_set() or not self.sampler.out.empty()
            ) and self.pending.room():
                try:
                    sample = self.sampler.out.get(timeout=0.05)
                except queue.Empty:
                    self._editor("flush")
                    continue
                try:
                    job = self.pending.begin(sample, self.calibration)
                    if job is None:
                        return
                    try:
                        self._prepare(job, self.reader, sample)
                    except Exception:
                        job.ready.set()
                        raise
                    del job
                finally:
                    self.sampler.out.task_done()
                    del sample
        except Exception as exc:
            self.fault = "reader: " + type(exc).__name__
            self.stop.set()
        finally:
            self._editor("close")
            self.pending.end()

    def _prepare(self, job, reader, sample):
        tick = time.perf_counter()
        self._editor("consume", sample)
        view = getattr(self.editor, "previous", None)
        if (
            self.adaptive
            and isinstance(view, dict)
            and view.get("observed")
            and view.get("at") == sample["at"]
        ):
            terms = view["observed"]
            if sample.get("gap") or terms != self.last_terms:
                self.edit_trigger.set()
            self.last_terms = terms
        else:
            self.last_terms = None
        self.metrics.record("exchange_editor", tick)
        tick = time.perf_counter()
        try:
            packet, body = recognize(reader, self.session, sample)
        except Exception as exc:
            packet, body = None, failure(job.meta, exc)
        self.metrics.record("exchange_decode", tick)
        if packet is not None:
            self._arm(packet, sample)
        else:
            self._editor("clear", "invalid_panel")
        self.recognized += 1
        self.last_recognition = sample["at"]
        self.pending.complete(job, sample, packet, body)

    def _commit(self, store, job):
        self.pressure.begin(job.meta["at"])
        try:
            self._persist(store, job)
        except Exception as exc:
            self.pressure.finish(exc)
            raise
        self.pressure.finish()

    def _persist(self, store, job):
        tick = time.perf_counter()
        self.pressure.mark("save")
        if "pixels" in job.sample:
            try:
                job.checkpoint = self._retry(
                    store.save, self.session, job.sample, job.meta["calibration"]
                )
            except ImageUnavailable:
                job.omitted = "image_error"
            else:
                self.pressure.panel_seq = self.pressure.seq = job.checkpoint
                self.saved += 1
        self.metrics.record("exchange_save", tick)
        self.pressure.mark("decode")
        job.ready.wait()
        if not job.body:
            raise RuntimeError("Panel preparation interrupted")
        body = job.body.decode("utf-8")
        payload = json.loads(body)
        packet = None if payload.get("reason") == "recognition_failed" else payload
        seq, retention = self._retry(
            store.publish,
            job.checkpoint,
            self.session,
            job.sample,
            job.meta,
            packet,
            body,
            job.tiles,
            job.omitted,
        )
        if job.checkpoint is None:
            self.pressure.panel_seq = self.pressure.seq = seq
            self.saved += 1
        self.pending.ack(job, retention)
        if isinstance(self.sampler.out, Admissions):
            self.sampler.out.published(seq, packet)
        self.pressure.mark("finish")
        self.retained = store.used.copy()
        self.evicted = store.expired.copy()
        self.written = store.written
        if packet is None:
            self.pressure.gap_seq = seq
            self.failed += 1
            self.last_failure = dict(at=job.meta["at"], reason="recognition_failed")
            return
        self.pressure.packet_seq = seq
        self.decoded += 1
        self.last_decode = job.meta["at"]
        self.detected += len(packet["cards"])
        self.partial += sum(c["ambiguous"] for c in packet["cards"])
        self.empty += int(packet["empty_counter"] and not packet["cards"])
        if any(g["reason"] == "unresolved_grid" for g in packet["gaps"]):
            self.unresolved += 1
        else:
            self.last_good_panel = packet["at"]

    def _arm(self, packet, sample):
        signature = [
            (
                c["slot"],
                c["label"],
                c["take"],
                c["give"],
                c["requested"],
                c["offered"],
                c["buy_badge"],
                c["sell_badge"],
            )
            for c in packet["cards"]
        ]
        if (
            self.adaptive
            and (signature or self.last_signature)
            and (sample.get("gap") or self.last_signature != signature)
        ):
            self.trigger.set()
        self.last_signature = signature

    def poll(self, eligible, exchange, capture):
        if self.fault or self.stop.is_set():
            return
        try:
            self._poll(time.monotonic(), eligible, exchange, capture)
        except Exception as exc:
            self.fault = "sampler: " + type(exc).__name__
            self.stop.set()
            LOG.warning("Order evidence stopped (%s)", self.fault)

    def _poll(self, t, eligible, exchange, capture):
        sampler = self.sampler
        if not eligible or not exchange:
            if self.active:
                self._editor("invalidate", "away" if not eligible else "hidden")
                sampler.poll(t, eligible, None, None)
                sampler.next_at = 0
                self.until = 0
                self.trigger.clear()
                self.edit_trigger.clear()
                self.active = False
            return
        self.active = True
        # Apply the existing burst backoff to both queues. Keep regular
        # sampling while a writer stall consumes volatile capacity.
        pending = sampler.out.qsize() + max(0, len(self.pending.items) - 1)
        if self.edit_trigger.is_set():
            self.edit_trigger.clear()
            if t >= self.cooldown and pending < 2:
                self.until, self.cooldown = t + 2.5, t + 3
                self.bursts += 1
                sampler.next_at = min(sampler.next_at, self.last_probe + 0.25)
        if self.trigger.is_set():
            self.trigger.clear()
            if t >= self.cooldown and pending < 2:
                self.until, self.cooldown = t + 1, t + 2
                self.bursts += 1
                sampler.next_at = min(sampler.next_at, self.last_probe + 0.25)
        if t < sampler.next_at:
            return
        if self.last_probe and t - self.last_probe > 1.25 and not sampler.gap:
            sampler._gap(self.last_attempt, "sampling_gap")
        scheduled = sampler.next_at
        self.last_probe = t
        self.last_attempt = utc()
        self.attempts += 1
        start = time.perf_counter()
        previous = sampler.sent
        detail = None

        def measured(*box):
            nonlocal detail
            tick = time.perf_counter()
            try:
                view = capture(*box)
                if view is None:
                    detail = getattr(capture, "rejection", None)
                return view
            except Exception as exc:
                detail = type(exc).__name__
                raise
            finally:
                self.metrics.record("exchange_grab", tick)

        sampler.poll(t, True, "exchange", measured)
        self.metrics.record("exchange_capture", start)
        # Carry the target deadline forward, avoiding cumulative tick jitter.
        # Never catch up missed work with a queue of rapid successive grabs.
        interval = 0.25 if t < self.until and pending < 2 else 0.5
        sampler.next_at = max(
            t + 0.25,
            (scheduled if scheduled and t - scheduled < 0.25 else t) + interval,
        )
        if sampler.gap:
            reason = sampler.latest_reason
            self._editor("invalidate", reason)
            self.consecutive += 1
            if reason == "queue_full":
                self.pressure.drop(self.last_attempt, t < self.until, pending)
            self.drops += int(reason == "queue_full")
            self.refused += int(reason != "queue_full")
            if not isinstance(detail, str):
                detail = None
            if detail:
                sampler.gap.setdefault("details", {})[reason] = detail
            self.failures[reason] = self.failures.get(reason, 0) + 1
            self.last_failure = dict(at=self.last_attempt, reason=reason, detail=detail)
        elif sampler.sent != previous:
            self.accepted += 1
            self.high_water = max(self.high_water, 1, sampler.out.qsize())
            self.last_sample = sampler.last_tick[1]
            self.consecutive = 0

    def close(self, timeout=1):
        start = time.perf_counter()
        self.stop.set()
        if self.worker.ident is not None:
            self.worker.join(timeout)
        self.pressure.shutdown = dict(
            at=utc(),
            finished=self.done,
            worker_alive=self.worker.is_alive(),
            wait_ms=round((time.perf_counter() - start) * 1000, 3),
            queued=self.sampler.out.qsize(),
            unsaved=self.accepted - self.saved,
            persistence=self.pending.status(),
            panel_seq=self.pressure.panel_seq,
            packet_seq=self.pressure.packet_seq,
            gap_seq=self.pressure.gap_seq,
            in_flight=self.pressure.active(),
        )
        return self.done
