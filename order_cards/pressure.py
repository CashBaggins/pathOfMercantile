"""Bounded, producer-local diagnostics. No pixel, item or exception payloads."""
from datetime import datetime, timezone
import time


def _ms(ns):
    return round(ns / 1_000_000, 3)


def _cpu():
    try:
        return time.thread_time_ns()
    except (AttributeError, OSError):
        return None


class Pressure:
    """Single worker updates immutable snapshots for the sampling thread.

    Stage boundaries cover consecutive work including SQLite context exit.
    Timing never acquires locks or touches files. Only health reads the FIFO.
    """

    def __init__(self):
        self.current = self.last = self.longest = self.failed = None
        self.panel_seq = self.packet_seq = self.gap_seq = None
        self.last_drop = None
        self.peaks = {}
        self.drop_stages = {}
        self.slow = self.overruns = 0
        self.shutdown = None

    def begin(self, at):
        self.wall, self.cpu = {}, {}
        self.evictions = self.reclaimed = self.written = 0
        self.start = time.perf_counter_ns()
        self.start_cpu = _cpu()
        self.started = datetime.now(timezone.utc).isoformat()
        self.seq = None
        self.current = at, "editor", self.start, self.start_cpu

    def mark(self, stage):
        if self.current is None:
            return
        at, previous, start, cpu = self.current
        now, thread = time.perf_counter_ns(), _cpu()
        self.wall[previous] = self.wall.get(previous, 0) + now - start
        if thread is not None and cpu is not None:
            self.cpu[previous] = self.cpu.get(previous, 0) + thread - cpu
        else:
            self.start_cpu = None
        self.current = at, stage, now, thread

    def finish(self, error=None):
        at, stage, _, _ = self.current
        self.mark("done")
        _, _, end, cpu = self.current
        result = dict(
            at=at,
            started=self.started,
            panel_seq=self.seq,
            elapsed_ms=_ms(end - self.start),
            thread_ms=_ms(cpu - self.start_cpu) if self.start_cpu is not None else None,
            wall_ms={k: _ms(v) for k, v in self.wall.items()},
            cpu_ms={k: _ms(v) for k, v in self.cpu.items()},
            insert_bytes=self.written,
            evicted=self.evictions,
            bytes_evicted=self.reclaimed,
            finished=datetime.now(timezone.utc).isoformat(),
        )
        if error is not None:
            result.update(
                stage=stage,
                error=getattr(error, "sqlite_errorname", type(error).__name__),
            )
            self.failed = result
        # The budgets here describe work duration only. Neither is a read gate.
        self.slow += int(result["elapsed_ms"] >= 250)
        self.overruns += int(result["elapsed_ms"] >= 500)
        if self.longest is None or self.longest["elapsed_ms"] < result["elapsed_ms"]:
            self.longest = result
        # One high-water duration per fixed internal stage, even when a
        # different stage accounts for the longest total job.
        peaks = self.peaks.copy()
        for key, duration in result["wall_ms"].items():
            if key not in peaks or duration > peaks[key]["ms"]:
                peaks[key] = dict(at=at, ms=duration)
        self.peaks = peaks
        self.last = result
        self.current = None

    def active(self):
        current = self.current
        if current is not None:
            at, stage, start, _ = current
            return dict(
                at=at, stage=stage, stage_ms=_ms(time.perf_counter_ns() - start)
            )

    def drop(self, at, burst, queued):
        # Point-in-time attribution only. A worker may have moved on since
        # Queue.full(), and several deadlines may fall in one long operation.
        active = self.active()
        stage = active["stage"] if active else "between_panels"
        self.drop_stages[stage] = self.drop_stages.get(stage, 0) + 1
        self.last_drop = dict(
            at=at,
            burst_window=burst,
            queued=queued,
            active=active,
            panel_seq=self.panel_seq,
            packet_seq=self.packet_seq,
        )

    def snapshot(self, observer):
        fifo = observer.sampler.out
        # Read one timestamp under Queue's existing short lock. Never copy a frame.
        with fifo.mutex:
            first = fifo.queue[0]["at"] if fifo.queue else None
        current = self.active()
        return dict(
            worker_alive=observer.worker.is_alive(),
            oldest_queued=first,
            in_flight=current,
            last_panel_seq=self.panel_seq,
            last_packet_seq=self.packet_seq,
            last_gap_seq=self.gap_seq,
            unsaved=max(0, observer.accepted - observer.saved),
            peaks=self.peaks,
            last=self.last,
            longest=self.longest,
            failed=self.failed,
            jobs_ge_250ms=self.slow,
            jobs_ge_500ms=self.overruns,
            last_drop=self.last_drop,
            drops_by_stage=self.drop_stages.copy(),
            shutdown=self.shutdown,
        )
