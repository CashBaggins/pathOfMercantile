"""Process-local capture checkpoints. No paused plan can outlive its scanner."""
from contextlib import contextmanager
from threading import Event, Thread
import time
import uuid

import scan_planner as planner
import scan_protocol as protocol


class FocusLost(SystemExit):
    """Bypass navigation retries until a new, explicit request."""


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


def request_resume(path, token):
    if protocol.read(path, {}).get("token") == token:
        protocol.write(path.with_suffix(".accept"), {"token": token})


def wait_for_request(profile, shared, state, count, groups, nav):
    scan, session = state["last_scan_id"], state["session"]
    path = marker(profile, session, scan)
    accept = path.with_suffix(".accept")
    token = uuid.uuid4().hex
    # Budget for re-opening the exchange as well as the remaining markets.
    until = state["started"] + protocol.CAPTURE_TIMEOUT - planner.estimate(groups)
    if until <= time.time():
        raise ValueError("No time to resume. Captures retained for history.")
    protocol.write(path, dict(token=token, count=count, until=until))
    try:
        while time.time() < until:
            focused = nav.game_is_focused()  # also checks for an overlay shutdown
            if protocol.read(accept, {}).get("token") == token:
                accept.unlink()
                if focused:
                    return until
            time.sleep(0.15)
        raise ValueError("Resume timed out. Captures retained for history.")
    finally:
        path.unlink(missing_ok=True)
        accept.unlink(missing_ok=True)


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
    for i in range(len(state["pairs"])):
        stem = f"scan_{scan:06d}_{i:03d}"
        dirs = [shared / d for d in ("pending", "completed", "failed")]
        if (
            sum((d / (stem + ".png")).is_file() for d in dirs) != int(i < count)
            or (shared / "failed" / (stem + ".png")).exists()
            or (i >= count and any(any(d.glob(stem + ".*")) for d in dirs))
        ):
            raise ValueError("Capture mismatch. Check the saved scan before continuing.")
        if i < count:
            meta = next(
                (protocol.read(d / (stem + ".json")) for d in dirs if (d / (stem + ".json")).exists()),
                {},
            )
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
    resume_by = None
    while True:
        try:
            with watching(nav):
                if resume_by is not None:
                    time.sleep(1)  # Give the operator time to release the trigger chord.
                    revalidate(profile, shared, state, config, request, len(checkpoint))
                    if time.time() >= resume_by:
                        raise ValueError("Resume expired")
                    if nav._exchange_layout():
                        raise FocusLost("Close the exchange before resuming.")
                nav.require_game_focus()
                cycle(scan, groups, checkpoint)
                return
        except FocusLost:
            if len(checkpoint) == total:
                return  # Only the optional closing Escape was interrupted.
            groups = remaining(config["trade_sessions"], len(checkpoint))
            resume_by = wait_for_request(profile, shared, state, len(checkpoint), groups, nav)
