"""Process-local capture checkpoints. No paused plan can outlive its scanner."""
from contextlib import contextmanager, ExitStack
from threading import Event, Thread
import time
import uuid

import scan_planner as planner
import scan_protocol as protocol


# One manual launch, including its optional focused child run. Separate from
# the session stop event and from the watcher's completed-result signal.
cancel_handle = None


def cancel_requested():
    if cancel_handle is None:
        return False
    import win32event
    return win32event.WaitForSingleObject(cancel_handle, 0) == win32event.WAIT_OBJECT_0


def check_cancel():
    if cancel_requested():
        raise SystemExit(protocol.EXIT_CANCELLED)


class FocusLost(SystemExit):
    """Bypass navigation retries until a new, explicit request."""


class BookUnverified(FocusLost):
    """No lot was published. Resume from the same checked prefix as focus loss."""


class DiscoveryProgress:
    """The next lot ordinal is independent of the number of saved screenshots."""

    def __init__(self, pairs, *, capture_id=None, service=None):
        self.pairs = pairs
        self.identity = dict(capture_id=capture_id, service=service) if capture_id and service else {}
        self.missing = {}
        self.visited = 0
        self.handoff = None

    def __len__(self):
        return self.visited

    def append(self, pair):
        if list(pair) != self.pairs[self.visited] or self.visited in self.missing:
            raise ValueError("Discovery lost its original lot order.")
        self.visited += 1

    def exclude(self, material):
        if material not in self.pairs[self.visited]:
            raise ValueError("Unresolved selector outside the current market.")
        for index in range(self.visited, len(self.pairs)):
            if material in self.pairs[index]:
                self.missing.setdefault(index, material)

    def skip(self):
        if self.visited not in self.missing:
            return False
        print(f"[EXCLUDED] Lot {self.visited:03d}: unresolved {self.missing[self.visited]}")
        self.visited += 1
        return True


def remaining(groups, count):
    result = []
    for group in groups:
        targets = group["target_currencies"]
        if count < len(targets):
            result.append(dict(group, target_currencies=targets[count:]))
        count = max(0, count - len(targets))
    return result


@contextmanager
def watching(nav):
    """Invalidate the current view on focus loss, including during typing or capture."""
    stop, lost = Event(), Event()

    def watch():
        try:
            while not stop.wait(0.02):
                if not nav.game_is_focused():
                    lost.set()
        finally:
            lost.set()

    thread = Thread(target=watch, daemon=True)
    nav.focus_lost = lost
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=0.3)
        nav.focus_lost = None


def marker(profile, session, scan):
    return planner.path(profile, session, scan).with_suffix(".pause.json")


def request_resume(path, token, *, cancel=False):
    if protocol.read(path, {}).get("token") == token:
        protocol.write(path.with_suffix(".accept"), dict(token=token, cancel=cancel))


def wait_for_request(profile, state, count, nav, *, book=False):
    scan, session = state["last_scan_id"], state["session"]
    path = marker(profile, session, scan)
    accept = path.with_suffix(".accept")
    token = uuid.uuid4().hex
    protocol.write(path, dict(token=token, count=count, book=book))
    try:
        while True:
            check_cancel()
            focused = nav.game_is_focused()  # also checks for an overlay shutdown
            try:
                decision = protocol.read(accept, {})
            except PermissionError:
                # A replacement may still have the token file open. No
                # authority to move. Use the existing paused poll cadence.
                decision = {}
            if decision.get("token") == token:
                if decision.get("cancel"):
                    raise SystemExit(protocol.EXIT_CANCELLED)
                if focused:
                    return
                # Invalidate an unfocused request even if another process
                # still has the response file open. Require a new resume.
                token = uuid.uuid4().hex
                protocol.write(path, dict(token=token, count=count, book=book))
            time.sleep(0.15)
    finally:
        for file in (path, accept):
            try:
                file.unlink(missing_ok=True)
            except PermissionError:
                # A stale token cannot authorize a later pause. Cleanup must
                # not replace a completed cancel with a preflight failure.
                print(f"[PAUSED] Could not clear {file.name}", flush=True)


def _saved_lot(dirs, stem, request):
    """The laptop archives PNG first, then metadata. Observe a crossing once more."""
    pending, _, failed = dirs
    for _ in range(2):
        images = [d for d in dirs if (d / (stem + ".png")).is_file()]
        sidecars = [d for d in dirs if (d / (stem + ".json")).is_file()]
        if len(images) != 1 or len(sidecars) != 1 or sidecars[0] not in (pending, images[0]):
            continue
        # Same eligibility as the terminal gate. This counts a saved
        # capture, never a verified market or a successful refresh.
        if images[0] == failed and not planner.discovery(request):
            break
        try:
            return protocol.read(sidecars[0] / (stem + ".json"))
        except FileNotFoundError:
            continue
    raise ValueError("Capture mismatch. Check the saved scan before continuing.")


def revalidate(profile, shared, state, config, request, count, missing=()):
    scan = state["last_scan_id"]
    if (
        protocol.read(shared / "run_state.json") != state
        or state["phase"] != "capturing"
        or state["pairs"] != protocol.pairs(config)
        or protocol.service_id(shared, state["league"]) != state["service"]
        or protocol.read(shared / "ocr_complete.json", {}).get("latest_complete_scan", -1) != scan - 1
        or protocol.read(profile / "live" / "last_processed.json", {}).get("last_processed_id", -1)
        != scan - 1
        or planner.resolve(profile, shared, state) != (config, request)
    ):
        raise ValueError("Scan or service changed. Captures retained for history.")
    dirs = [shared / d for d in ("pending", "completed", "failed")]
    for i in range(len(state["pairs"])):
        stem = f"scan_{scan:06d}_{i:03d}"
        if i >= count or i in missing:
            if any(any(d.glob(stem + ".*")) for d in dirs):
                raise ValueError("Capture mismatch. Check the saved scan before continuing.")
        else:
            meta = _saved_lot(dirs, stem, request)
            if (
                meta.get("session") != state["session"]
                or meta.get("scan_id") != scan
                or meta.get("lot_id") != stem
                or meta.get("league") != state["league"]
                or [meta.get("currency_have"), meta.get("currency_want")] != state["pairs"][i]
            ):
                raise ValueError("Capture identity changed. Check saved evidence.")


def run(profile, shared, session, scan, config, request, cycle, nav, *, handoff=None, incoming=None):
    state = protocol.read(shared / "run_state.json")
    if (state["session"], state["last_scan_id"]) != (session, scan):
        raise ValueError("Scan superseded")
    discovery = planner.discovery(request)
    checkpoint = (DiscoveryProgress(state["pairs"], capture_id=state.get("capture_id"),
                                    service=state.get("service")) if discovery else [])
    if discovery:
        checkpoint.handoff = handoff
    missing = checkpoint.missing if discovery else {}
    total = len(protocol.pairs(config))
    groups = config["trade_sessions"]
    resuming = False
    while True:
        try:
            with ExitStack() as guard:
                check_cancel()
                # Retain the original focus latch across the queue drain and the run switch.
                if incoming:
                    guard.enter_context(incoming.guard.pop_all())
                    paused = incoming.interrupted
                    incoming = None
                    if paused:
                        raise FocusLost("Close the exchange before the focused check.")
                    nav.require_game_focus()
                    nav.verify_closed_exchange()
                else:
                    guard.enter_context(watching(nav))
                if resuming:
                    time.sleep(1)  # Give the operator time to release the trigger chord.
                    revalidate(profile, shared, state, config, request, len(checkpoint), missing)
                    if nav._exchange_layout(resuming=True):
                        raise FocusLost("Close the exchange before resuming.")
                check_cancel()
                nav.require_game_focus()
                if not (resuming and handoff and handoff.boundary(checkpoint, interrupted=True)):
                    try:
                        cycle(scan, groups, checkpoint)
                    except FocusLost:
                        check_cancel()
                        if not handoff or not handoff.boundary(checkpoint, interrupted=True):
                            raise
                check_cancel()
                if handoff and handoff.info:
                    handoff.guard = guard.pop_all()
                break
        except FocusLost as exc:
            check_cancel()
            if len(checkpoint) == total:
                break  # Only the optional closing Escape was interrupted.
            if request.get("preview_ref"):
                from early_check import note_pause
                note_pause(profile, state, request)
            saved = len(checkpoint) - sum(i < len(checkpoint) for i in missing)
            print(f"[PAUSED] Scan {scan}, {saved}/{total} saved: {exc}", flush=True)
            groups = remaining(config["trade_sessions"], len(checkpoint))
            wait_for_request(profile, state, saved, nav, book=isinstance(exc, BookUnverified))
            resuming = True
    if missing:
        # Local explanation only. Never write substitute captures or alter the
        # immutable checklist the laptop uses to validate lot numbers.
        path = planner.path(profile, session, scan).with_suffix(".omissions.json")
        try:
            protocol.write(path, dict(capture_id=state["capture_id"], missing=missing))
        except OSError as exc:
            print(f"[EXCLUDED] Could not save selector reasons. Gaps remain unverified: {exc}")
