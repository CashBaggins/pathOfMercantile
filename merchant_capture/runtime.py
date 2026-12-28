"""Isolated child of campaign_gold. Read window metadata, never supply game input."""
from contextlib import ExitStack, closing
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import queue
import threading
from pathlib import Path
import sys
import time

import cv2 as cv

from .bridge import CHILD_WAIT, EXCHANGE_UNFINISHED
from .live import Session, ocr_binary
from .producer import ownership

LOG = logging.getLogger(__name__)

# Shared deadline, not additive joins. Leave room for diagnostics and child exit.
DRAIN_SECONDS = CHILD_WAIT - 1.0


class Desktop:
    """Recheck consent, foreground process and coverage for every rectangle."""

    def __init__(self):
        import win32gui
        import win32process

        # Match the recorder's native client coordinates before the first
        # geometry check, including desktops with mixed display scaling.
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        self.win = win32gui
        self.process = win32process
        self.grabber = None
        self.pid = int(os.environ.get("POM_DESKTOP_GAME", "0"))

    def close(self):
        if self.grabber:
            self.grabber.close()

    def tick(self, owner, msg):
        now = time.time()
        exchange = getattr(owner, "exchange", None)
        labels = getattr(owner, "selector", None)
        hwnd, pid = msg["hwnd"], msg["pid"]
        age = time.monotonic() - msg["t"]
        if (
            not msg["eligible"]
            or not 0 <= age <= 0.75
            or not hwnd
            or not pid
            or (self.pid and self.pid != pid)
        ):
            owner.poll(now, False, None, None)
            if exchange is not None:
                exchange.poll(False, False, None)
            if labels is not None:
                labels.poll(time.monotonic(), None, None)
            return
        self.pid = pid

        def capture(x, y, w, h):
            win = self.win
            capture.rejection = "foreground or layout changed"
            if (
                win.GetForegroundWindow() != hwnd
                or self.process.GetWindowThreadProcessId(hwnd)[1] != pid
                or win.GetWindowText(hwnd) != "Path of Exile 2"
                or win.GetClientRect(hwnd) != (0, 0, 2560, 1440)
                or x < 0
                or y < 0
                or x + w > 2560
                or y + h > 1440
            ):
                return None
            if self.grabber is None:
                import mss

                self.grabber = mss.mss()
            left, top = win.ClientToScreen(hwnd, (x, y))
            if any(
                win.WindowFromPoint((left + dx, top + dy)) != hwnd
                for dx in (0, w // 2, w - 1)
                for dy in (0, h // 2, h - 1)
            ):
                capture.rejection = "covered"
                return None
            image = self.grabber.grab((left, top, left + w, top + h))
            if win.GetForegroundWindow() == hwnd and win.ClientToScreen(
                hwnd, (x, y)
            ) == (left, top):
                return image
            capture.rejection = "focus or origin changed"
            return None

        owner.poll(now, True, msg["panel"], capture)
        if exchange is not None:
            # A tentative heading can start sampling earlier. A second title
            # check inside each crop is mandatory before any pixels leave here.
            fresh = 0 <= time.monotonic() - msg["t"] <= 0.75
            exchange.poll(
                fresh, msg["panel"] == "exchange" or msg.get("exchange_hint"), capture
            )
        if labels is not None:
            tick = time.monotonic()
            hint = msg.get("selector_hint") if 0 <= tick - msg["t"] <= 0.75 else None
            labels.poll(tick, hint, capture)
            if hint:
                owner.metrics.record("selector", tick)


def _snapshot(owner, state, consumer=None):
    """Small private diagnostics. Never put OCR text or balances here."""
    stored = owner.stored.copy()
    if stored["notice"] or stored["balance"]:
        evidence = "pixels"
    elif stored["quiet"]:
        evidence = "quiet_only"
    elif stored["gap"]:
        evidence = "gaps_only"
    else:
        evidence = "waiting"
    info = dict(
        session=owner.sid,
        gold=owner.gold,
        t=time.time(),
        state=state,
        capture=owner.probe.health(),
        stored=stored,
        evidence=evidence,
        high_water=owner.high_water,
        drops=owner.drops,
        pixel_bytes=owner.pixel_bytes,
        over_budget=owner.omitted,
        recognition_errors=owner.recognition_errors,
        persistence=owner.persistence(),
        ocr=owner.ocr_mode,
        fault=owner.failure,
        calibration=owner.calibration,
        timings=owner.metrics.snapshot(),
        consumer=consumer is not None,
        earnings=getattr(consumer, "status", None),
        earnings_error=getattr(consumer, "last_error", None),
    )
    exchange = getattr(owner, "exchange", None)
    info["exchange"] = (
        exchange.health()
        if exchange
        else dict(status="unavailable", fault=getattr(owner, "exchange_error", None))
    )
    labels = getattr(owner, "selector", None)
    info["selector"] = labels.health() if labels else {"state": "unavailable"}
    return info


def _publish(path, info, cancelled=None):
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(info), encoding="utf8")
        if cancelled is None or not cancelled.is_set():
            os.replace(tmp, path)
            return True
    except (OSError, TypeError, ValueError):
        LOG.warning("Cannot publish merchant diagnostics")
    return False


def status(owner, state, consumer=None, *, pulse=None):
    info = _snapshot(owner, state, consumer)
    if pulse is not None:
        info["publication"] = pulse.metrics()
    _publish(owner.folder / "health.json", info)


class Heartbeat:
    """Only recorder ticks can refresh health. A stalled writer cannot timestamp it."""

    interval = 3.0

    def __init__(self, owner):
        self.path = owner.folder / "health.json"
        self.pending = queue.Queue(1)
        self.cancelled = threading.Event()
        self.final = None
        self.final_cancelled = threading.Event()
        self.skipped = self.failures = 0
        self.last_ms = None
        self.thread = threading.Thread(
            target=self._run, name="capture-health", daemon=True
        )
        self.thread.start()
        self.due = time.monotonic() + self.interval

    def _run(self):
        while True:
            info = self.pending.get()
            try:
                if info is None:
                    if self.final is not None and not self.final_cancelled.is_set():
                        _publish(self.path, self.final, self.final_cancelled)
                    return
                start = time.perf_counter()
                if not _publish(self.path, info, self.cancelled):
                    if self.cancelled.is_set():
                        self.skipped += 1
                    else:
                        self.failures += 1
                self.last_ms = round((time.perf_counter() - start) * 1000, 3)
            finally:
                self.pending.task_done()

    def poll(self, owner, consumer):
        now = time.monotonic()
        if now < self.due:
            return
        self.due = now + self.interval
        # Only health summaries coalesce. Never remove a queued panel.
        self._discard()
        try:
            info = _snapshot(owner, "open", consumer)
        except Exception as exc:
            # Losing health is observable via the existing stale clock. Never
            # interrupt acquisition or re-date the previous good snapshot.
            LOG.warning("Health snapshot failed (%s)", type(exc).__name__)
            self.failures += 1
            return
        info["publication"] = self.metrics()
        self.pending.put_nowait(info)

    def metrics(self):
        return dict(
            skipped=self.skipped, failures=self.failures, previous_ms=self.last_ms
        )

    def _discard(self):
        try:
            self.pending.get_nowait()
            self.pending.task_done()
            self.skipped += 1
        except queue.Empty:
            pass

    def stop(self, final=None):
        self.cancelled.set()
        self._discard()
        self.final = final
        self.pending.put_nowait(None)


def attach(profile, owner):
    # The financial reader is optional, and owns its own background connection.
    import earnings_runtime
    from ascan_settings import PROFILE

    # Alternate profiles are isolated replay fixtures. Never let a fixture
    # fall back to the user's normal reporting directory.
    overrides = (
        {} if profile.resolve() == PROFILE.resolve() else {"output": profile / "shadow"}
    )
    return earnings_runtime.start(
        owner.path, owner.sid, profile, exclusive=True, **overrides
    )


def _finish(owner, stopped, final, consumer, pulse):
    deadline = time.monotonic() + DRAIN_SECONDS
    exchange = owner.exchange
    if pulse is not None:
        pulse.cancelled.set()
    # No more submissions. The ordered writer drains concurrently with
    # merchant cleanup, including any checkpointless, body-only tail.
    if exchange:
        exchange.stop.set()
    try:
        if owner.selector:
            owner.selector.close()
        if not stopped:
            owner.probe.emit(time.time(), "gap", reason="recorder disconnected")
        closed = owner.close(final=final)
    finally:
        # Even a failed merchant close cannot strand accepted order evidence.
        incomplete = False
        if exchange and not exchange.close(timeout=max(0, deadline - time.monotonic())):
            incomplete = bool(exchange.accepted)
            if incomplete:
                LOG.warning(
                    "Exchange shutdown unfinished: accepted=%d saved=%d decoded=%d",
                    exchange.accepted,
                    exchange.saved,
                    exchange.decoded,
                )
    state = "closed" if closed else "paused" if not final else "pending"
    if consumer is not None:
        try:
            if not consumer.close(
                producer_closed=closed, timeout=max(0, deadline - time.monotonic())
            ):
                LOG.warning("Consumer shutdown deferred")
        except Exception:
            LOG.exception("Consumer shutdown deferred")
    # Only the merchant producer decides whether its own stream is closed.
    if not owner.written.is_set():
        state = "interrupted"
    if pulse is None:
        status(owner, state, consumer)
    else:
        # Use the existing single writer. Never add an unbounded synchronous
        # health replacement at the end of an otherwise bounded drain.
        info = _snapshot(owner, state, consumer)
        info["publication"] = pulse.metrics()
        pulse.stop(info)
        pulse.thread.join(timeout=0.25)
        if pulse.thread.is_alive():
            pulse.final_cancelled.set()
            LOG.warning("Health publisher blocked at shutdown")
    return not incomplete


def serve(profile, sid, lines, desktop):
    folder = profile / "live" / "merchant"
    with ExitStack() as lease:
        lease.enter_context(ownership(folder))
        owner = Session(folder, sid, ocr_binary())
        owner.start()
        consumer = None
        final = False
        stopped = False
        owner.exchange = None
        owner.selector = None
        pulse = None
        try:
            try:
                from order_cards.archive import capture_folder
                from selector_capture import Collector

                owner.selector = Collector(capture_folder(profile) / "selector-review")
            except Exception as exc:
                LOG.warning("Picker collection unavailable (%s)", type(exc).__name__)
            try:
                from order_cards.capture import Observer

                observer = Observer(profile, owner.gold, owner.metrics)
                observer.start()
                owner.exchange = observer
            except Exception as exc:
                owner.exchange_error = type(exc).__name__
                LOG.warning("Exchange observer unavailable (%s)", owner.exchange_error)
            try:
                consumer = attach(profile, owner)
            except Exception:
                LOG.exception("Earnings consumer unavailable. Preserving inputs")
            status(owner, "open", consumer)
            try:
                pulse = Heartbeat(owner)
            except RuntimeError:
                LOG.warning("Health helper unavailable, using original cadence")
            next_check = time.monotonic() + 15
            for line in lines:
                msg = json.loads(line)
                if msg.get("stop"):
                    final = bool(msg["final"])
                    stopped = True
                    break
                desktop.tick(owner, msg)
                if pulse is not None:
                    pulse.poll(owner, consumer)
                elif time.monotonic() >= next_check:
                    status(owner, "open", consumer)
                    next_check = time.monotonic() + 15
        finally:
            try:
                finished = _finish(owner, stopped, final, consumer, pulse)
            finally:
                if pulse is not None and pulse.final is None:
                    pulse.stop()
                # A timed-out system call may still return. Never let a new
                # producer race that writer, even when serve runs in-process.
                if owner.exchange and owner.exchange.worker.is_alive():
                    held = lease.pop_all()
                    owner.exchange.writer_exited.add_done_callback(
                        lambda _: held.close()
                    )
        return finished


def main():
    profile = Path(sys.argv[1])
    folder = profile / "live" / "merchant"
    folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        handlers=[
            RotatingFileHandler(
                folder / "capture.log",
                maxBytes=128 * 1024,
                backupCount=1,
                encoding="utf8",
            )
        ],
    )
    cv.setNumThreads(1)
    try:
        with closing(Desktop()) as desktop:
            if not serve(profile, sys.argv[2], sys.stdin.buffer, desktop):
                raise SystemExit(EXCHANGE_UNFINISHED)
    except Exception:
        LOG.exception("Merchant companion failed")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
