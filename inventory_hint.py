"""Foreground-only, transient single-key hint during the recorder's existing sleep.

Only a successful visual check may shorten the wait. Never issue an input,
produce a point, or consume an observation. One recorder thread, no hooks.
"""
import json
import time


class Pilot:
    # At most two heading checks per hidden interval. Leave room for the
    # ordinary poll instead of racing it at the end of the interval.
    STEP = .032
    RESERVE = .080

    # Use one high-resolution clock for relative deadlines. Older Windows
    # Python versions can round time.monotonic() to a 15.625 ms clock tick.
    def __init__(self, focused, down, heading, *, now=time.perf_counter, sleep=time.sleep):
        self.focused, self.down, self.heading = focused, down, heading
        self.now, self.sleep = now, sleep
        self.armed = False
        self.window = self.trial = None
        self.awaiting = {}
        self.stats = dict(windows=0, checks=0, faults=0, late_10ms=0,
                          early=self._group(), normal=self._group())

    @staticmethod
    def _group():
        return dict(opportunities=0, queued=0, delivered=0, positive=0, located=0,
                    positive_ahead=0, positive_lead_ms=0, delivered_ahead=0)

    def _outcomes(self, extra, rows):
        """Pair each visual opportunity with only the very next ordinary attempt."""
        due = None
        if self.trial is not None:
            group, serial, deadline = self.trial
            self.trial = None
            due = deadline
            extra.retain_next_poll()
            if extra.opening and extra.serial == serial+1:
                group["queued"] += 1
                lead = max(0, int(1000*(deadline-self.now())))
                if len(self.awaiting) >= 8:
                    self.awaiting.pop(next(iter(self.awaiting)))
                self.awaiting[f"{extra.opening}/{extra.serial}"] = (group, lead, deadline)
        for row in rows:
            pending = self.awaiting.pop(row.get("id"), None)
            if pending and row.get("mask") and not row.get("gap"):
                group, lead, deadline = pending
                group["delivered"] += 1
                # Queue lead and delivered lead answer different questions.
                # Keep only aggregates. No hint state goes to the trace.
                group["delivered_ahead"] += int(self.now() < deadline)
                if "+" in row["mask"]:
                    group["positive"] += 1
                    group["located"] += int(bool(row.get("area") and row.get("seed")))
                    group["positive_ahead"] += int(lead > 0)
                    group["positive_lead_ms"] += lead
        return due

    def _inspect(self, hwnd, extra, capture, end):
        if self.window != hwnd:
            self.armed = False
            self.window = hwnd
        self.stats["windows"] += 1
        # Acquire a release before an edge. Ignore startup, repeats, a held
        # key on refocus and the unreliable historical low bit. No hint queue.
        check = None
        for step in range(10):
            if self.now()+self.RESERVE >= end:
                break
            if not self.focused(hwnd):
                self.window = None
                break
            if check is None:
                pressed = self.down()
                if not self.focused(hwnd):
                    self.window = None
                    break
                if not pressed:
                    self.armed = True
                elif self.armed:
                    self.armed = False
                    check = step+1
            elif step == check or step == check+2:
                self.stats["checks"] += 1
                if self.heading(capture, extra.reader):
                    if self.focused(hwnd) and self.now()+self.RESERVE < end:
                        # Every eligible visual match can advance this tick.
                        # Keep the former control counter at zero for older reports.
                        group = self.stats["early"]
                        group["opportunities"] += 1
                        self.trial = group, extra.serial, end
                        return True
                    self.window = None
                    break
                if step == check+2:
                    break
            if self.now()+self.STEP+self.RESERVE >= end:
                break
            self.sleep(self.STEP)
        return False

    def wait(self, delay, hwnd, extra, capture, rows, eligible):
        if self.stats["faults"]:
            self.sleep(delay)
            return
        end = self.now()+delay
        inspected = False
        try:
            due = self._outcomes(extra, rows)
            if due is not None:
                # Preserve the normal opportunity. Never compress the 80 ms
                # visible-wallet delay or defer a scheduled exchange check.
                if delay == .08:
                    end = max(end, due)
                elif delay == .10:
                    end = min(end, due)
                else:
                    end = due
            if (eligible and due is None and not extra.audit and not extra.opening
                    and not extra.pending.full()):
                inspected = True
                if self._inspect(hwnd, extra, capture, end):
                    return
            else:
                self.window = None
        except Exception:
            # Missing API, changing window or optional instrumentation error.
            # Disable acceleration and preserve the original deadline.
            self.stats["faults"] += 1
            self.window = self.trial = None
            self.awaiting.clear()
        if self.window is None:
            self.armed = False
        remaining = end - self.now()
        if remaining > 0:
            self.sleep(remaining)
        if inspected and self.now() - end > .010:
            self.stats["late_10ms"] += 1

    def report(self):
        return "Inventory pilot " + json.dumps(self.stats, sort_keys=True)


def windows(pid):
    """Called only with a pinned session process and enabled probe."""
    import win32api
    import win32gui
    import win32process
    from inventory_probe import _anchor

    def focused(hwnd):
        return (hwnd and win32gui.GetForegroundWindow() == hwnd
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and win32gui.GetForegroundWindow() == hwnd)

    def down():
        return bool(win32api.GetAsyncKeyState(0x49) & 0x8000)

    return Pilot(focused, down, lambda capture, reader: _anchor(capture, reader, 3))
