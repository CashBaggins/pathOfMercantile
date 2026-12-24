"""Process-local capture checkpoints. No paused plan can outlive its scanner."""
from contextlib import contextmanager
from threading import Event, Thread
import time
import uuid

import scan_planner as planner
import scan_protocol as protocol


class FocusLost(SystemExit):
    """Bypass navigation retries until a new, explicit request."""


class BookUnverified(FocusLost):
    """No lot was published. Resume from the same checked prefix as focus loss."""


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
            focused = nav.game_is_focused()  # also checks for an overlay shutdown
            decision = protocol.read(accept, {})
            if decision.get("token") == token:
                accept.unlink()
                if decision.get("cancel"):
                    raise SystemExit(protocol.EXIT_CANCELLED)
                if focused:
                    return
            time.sleep(0.15)
    finally:
        path.unlink(missing_ok=True)
        accept.unlink(missing_ok=True)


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


def revalidate(profile, shared, state, config, request, count):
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
        if i >= count and any(any(d.glob(stem + ".*")) for d in dirs):
            raise ValueError("Capture mismatch. Check the saved scan before continuing.")
        if i < count:
            meta = _saved_lot(dirs, stem, request)
            if (
                meta.get("session") != state["session"]
                or meta.get("scan_id") != scan
                or meta.get("lot_id") != stem
                or meta.get("league") != state["league"]
                or [meta.get("currency_have"), meta.get("currency_want")] != state["pairs"][i]
            ):
                raise ValueError("Capture identity changed. Check saved evidence.")


def run(profile, shared, session, scan, config, request, cycle, nav):
    state = protocol.read(shared / "run_state.json")
    if (state["session"], state["last_scan_id"]) != (session, scan):
        raise ValueError("Scan superseded")
    checkpoint = []
    total = len(protocol.pairs(config))
    groups = config["trade_sessions"]
    resuming = False
    while True:
        try:
            with watching(nav):
                if resuming:
                    time.sleep(1)  # Give the operator time to release the trigger chord.
                    revalidate(profile, shared, state, config, request, len(checkpoint))
                    if nav._exchange_layout():
                        raise FocusLost("Close the exchange before resuming.")
                nav.require_game_focus()
                cycle(scan, groups, checkpoint)
                return
        except FocusLost as exc:
            if len(checkpoint) == total:
                return  # Only the optional closing Escape was interrupted.
            print(f"[PAUSED] Scan {scan}, {len(checkpoint)}/{total} saved: {exc}", flush=True)
            groups = remaining(config["trade_sessions"], len(checkpoint))
            wait_for_request(profile, state, len(checkpoint), nav, book=isinstance(exc, BookUnverified))
            resuming = True
