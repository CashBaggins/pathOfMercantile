"""Exchange observations in the merchant child. No window, input or journal APIs."""
from contextlib import closing
from datetime import datetime, timezone
import logging
import queue
import threading
import time

from execution_capture import Sampler
from .archive import Store, capture_folder, spool_path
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
    """One producer in Desktop.tick and one bounded, lower-priority consumer."""

    def __init__(self, profile, session, metrics, *, adaptive=True):
        self.profile, self.session, self.metrics = profile, session, metrics
        self.pack = capture_folder(profile) / "controls.npz"
        self.sampler = GuardedSampler(capacity=3, interval=0.25, heartbeat=0.25)
        self.stop = threading.Event()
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

    def start(self):
        if not self.pack.is_file():
            self.fault = "missing private controls"
            LOG.warning("Order observer missing private controls")
            return
        self.worker.start()

    def health(self):
        if self.fault:
            status = "failed"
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
        elif not self.decoded:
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

    def _run(self):
        stage = "archive"
        try:
            with closing(Store(spool_path(self.profile))) as store:
                stage = "controls"
                reader = Reader(self.pack)
                self.calibration = reader.calibration
                stage = "recovery"
                self.recovered, self.failed = store.recover(reader)
                self.retained = store.used.copy()
                prev = store.db.execute(
                    "SELECT at FROM events ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                start = utc()
                self.pressure.gap_seq = store.gap(
                    self.session, prev[0] if prev else start, start, "observer_start"
                )
                store.pressure = self.pressure
                try:
                    from .editor_feed import Feed

                    self.editor = Feed(self.profile, self.session)
                    self._editor("open")
                    if self.editor is not None:
                        self.editor.pressure = self.pressure
                except Exception as exc:
                    self.editor_error = type(exc).__name__
                self.ready = True
                stage = "storage"
                while not self.stop.is_set() or not self.sampler.out.empty():
                    try:
                        sample = self.sampler.out.get(timeout=0.1)
                    except queue.Empty:
                        self._editor("flush")
                        continue
                    try:
                        self._consume(store, reader, sample)
                    finally:
                        self.sampler.out.task_done()
                gap = self.sampler.close_gap()
                if gap:
                    self.pressure.gap_seq = store.gap(self.session, **gap)
                end = utc()
                self.pressure.gap_seq = store.gap(
                    self.session,
                    gap["stop"] if gap else self.last_sample or start,
                    end,
                    "observer_stop",
                )
                self.active = False
                self.done = True
        except Exception as exc:
            self.fault = stage + ": " + type(exc).__name__
            LOG.warning("Order evidence stopped (%s)", self.fault)
        finally:
            self._editor("clear", "stopped")

    def _consume(self, store, reader, sample):
        self.pressure.begin(sample["at"])
        try:
            self._process(store, reader, sample)
        except Exception as exc:
            self.pressure.finish(exc)
            raise
        self.pressure.finish()

    def _process(self, store, reader, sample):
        # Publish fresh terms before potentially slow archive commits. The
        # guarded sampler has already checked the title and screen ownership.
        # Recovery never enters this path.
        tick = time.perf_counter()
        self._editor("consume", sample)
        # A fast order may be terminal on its first card. Arm from visible
        # changes before archive writes. Editor values never enter card OCR.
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
        start = time.perf_counter()
        self.pressure.mark("save")
        seq = store.save(self.session, sample, reader.calibration)
        self.pressure.panel_seq = self.pressure.seq = seq
        self.pressure.mark("decode")
        self.saved += 1
        self.metrics.record("exchange_save", start)
        tick = time.perf_counter()
        packet = store.decode(seq, reader, sample)
        if packet is None:
            self.pressure.gap_seq = seq
        else:
            self.pressure.packet_seq = seq
        self.pressure.mark("finish")
        self.metrics.record("exchange_decode", tick)
        self.retained = store.used.copy()
        self.evicted = store.expired.copy()
        self.written = store.written
        if packet is None:
            self._editor("clear", "invalid_panel")
            self.failed += 1
            self.last_failure = dict(at=sample["at"], reason="recognition_failed")
            return
        self.decoded += 1
        self.last_decode = sample["at"]
        self.detected += len(packet["cards"])
        self.partial += sum(c["ambiguous"] for c in packet["cards"])
        self.empty += int(packet["empty_counter"] and not packet["cards"])
        if any(g["reason"] == "unresolved_grid" for g in packet["gaps"]):
            self.unresolved += 1
        else:
            self.last_good_panel = packet["at"]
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
        pending = sampler.out.qsize()
        if self.edit_trigger.is_set():
            self.edit_trigger.clear()
            if t >= self.cooldown and pending < 2:
                self.until, self.cooldown = t + 2.5, t + 3
                self.bursts += 1
                sampler.next_at = min(sampler.next_at, self.last_probe + 0.25)
        if self.trigger.is_set():
            self.trigger.clear()
            if t >= self.cooldown:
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
            panel_seq=self.pressure.panel_seq,
            packet_seq=self.pressure.packet_seq,
            gap_seq=self.pressure.gap_seq,
            in_flight=self.pressure.active(),
        )
        return self.done
