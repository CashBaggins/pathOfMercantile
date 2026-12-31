"""One explicit choice of a displayed preliminary route. Never an order authority."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from tempfile import NamedTemporaryFile

import scan_planner as planner
import scan_protocol as protocol


def now():
    return datetime.now(timezone.utc).isoformat()


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def choose(preview, index, pressed):
    """Use the detached snapshot held at key-down, even if a new revision has arrived."""
    if (preview.get("waiting") or preview.get("kind") != "discovery" or preview.get("advisory") is not True
            or preview["source_scan"] != preview["scan_id"] or not preview["revision"]
            or type(index) is not int or not 0 <= index < min(3, len(preview["items"]))):
        raise ValueError("No displayed discovery choice.")
    item = preview["items"][index]
    candidate = item["candidate"]
    if (item["index"] != index or item["status"] != "supported" or item["missing"]
            or not candidate or not item["terms"]
            or [[o["give"], o["take"]] for o in item["terms"]] != candidate["legs"]
            or not planner.dependencies(candidate) <= planner.normalize([b["pair"] for b in item["books"]])):
        raise ValueError("Incomplete discovery choice.")
    data = {k: preview[k] for k in ("session", "league", "scan_id", "capture_id", "service",
                                   "revision", "generation", "as_of_utc", "requested", "usable")}
    return dict(data, pressed=pressed, item=deepcopy(item))


def slot(profile, state):
    return planner.path(profile, state["session"], state["last_scan_id"]).with_suffix(".choice.json")


def claim(path, value):
    """Create exactly once. A final boundary and a late key cannot both win."""
    packet = json.dumps(value, allow_nan=False)
    stream = NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    try:
        with stream:
            stream.write(packet)
        os.link(stream.name, path)
        return True
    except FileExistsError:
        return False
    finally:
        try:
            os.unlink(stream.name)
        except OSError as exc:
            print(f"[CHECK] Cannot remove temporary choice file: {exc}")


def queue(profile, state, pick):
    if (state.get("phase") != "capturing" or state["last_scan_id"] != pick["scan_id"]
            or any(state[k] != pick[k] for k in ("session", "league", "capture_id", "service"))):
        return False
    return claim(slot(profile, state), pick)


def verify_pick(pick, state, boundary):
    item = pick["item"]
    if (state["last_scan_id"] != pick["scan_id"] or pick["requested"] != len(state["pairs"])
            or any(state[k] != pick[k] for k in ("session", "league", "capture_id", "service"))
            or not 0 < boundary <= len(state["pairs"])):
        raise ValueError("Wrong early-check identity.")
    prefix = {f"scan_{pick['scan_id']:06d}_{i:03d}": p for i, p in enumerate(state["pairs"][:boundary])}
    if any(prefix.get(b["lot_id"]) != b["pair"] or not b["depth"] for b in item["books"]):
        raise ValueError("Choice outside the captured markets.")
    selected = item["candidate"]
    expected = deepcopy(selected)
    planner._keep_comparisons(expected, planner.normalize(state["pairs"]))
    if (expected != selected or not planner.dependencies(expected) <=
            planner.normalize([b["pair"] for b in item["books"]])):
        raise ValueError("Missing comparison books.")
    return selected


def reference(pick):
    return dict(scan_id=pick["scan_id"], capture_id=pick["capture_id"],
                revision=pick["revision"], index=pick["item"]["index"], digest=fingerprint(pick))


def check_source(profile, state, request, proof):
    """Only the active child can authorize this one new capture. Never use a preview as a price."""
    ref = request["preview_ref"]
    pick = protocol.read(slot(profile, state))
    handoff = state.get("handoff", {})
    prior = planner.path(profile, state["session"], state["last_scan_id"])
    receipt = protocol.read(prior.with_suffix(".result.json"))
    if (not proof or proof != handoff or state["phase"] != "finished"
            or reference(pick) != ref or ref != handoff["ref"]
            or receipt.get("handoff") != handoff or receipt.get("profitable") is not False
            or receipt.get("session") != state["session"] or receipt.get("scan_id") != state["last_scan_id"]
            or request["selected"] != verify_pick(pick, state, handoff["boundary"])):
        raise ValueError("Early-check source changed.")


def archive_only(profile, state, report, request):
    """Keep all verified books and omissions. Never rank, value holdings or authorize a trade here."""
    import discovery_coverage
    if not planner.discovery(request):
        raise ValueError("Expected discovery.")
    info = state["handoff"]
    boundary = info["boundary"]
    pick = protocol.read(slot(profile, state))
    verify_pick(pick, state, boundary)
    if reference(pick) != info["ref"]:
        raise ValueError("Discovery choice changed.")
    for entry in report["markets"][boundary:]:
        if entry["status"] not in ("unvisited", "excluded") or entry["utc"]:
            raise ValueError("Unexpected lot past the handoff boundary.")
    report.update(status="early_stop", handoff=info)
    result = discovery_coverage.empty_result(report, request)
    # The normal explicit null means "no opportunity found" to research consumers.
    result.pop("best_loop")
    result["plan"].update(mode="early_stop")
    result.update(handoff=info, preliminary=pick)
    return result


def note_pause(profile, state, request):
    outcome(profile, dict(plan=request, session=state["session"], scan_id=state["last_scan_id"],
                          timestamp=now(), paused=True))


def outcome(profile, record):
    """Append the linked verification outcome, never an execution or settlement."""
    try:
        plan = record.get("plan") or {}
        ref = plan.get("preview_ref")
        if not ref:
            return
        path = planner.path(profile, record["session"], ref["scan_id"]).with_suffix(".choice.jsonl")
        status = ("paused" if record.get("paused") else "unavailable" if record.get("problem") else
                  "verified_quote" if record.get("profitable") else "no_matching_quote")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(utc=now(), status=status, scan_id=record["scan_id"],
                                         ref=ref, issued=record["timestamp"])) + "\n")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"[CHECK] Could not record focused outcome: {exc}")


def _name(capture_id):
    return "Local\\MercantileCheck-" + capture_id


def notify(state):
    """Wake only this child. The notification is a hint. Recheck all real receipts before capture."""
    import win32event
    import win32api
    try:
        handle = win32event.OpenEvent(2, False, _name(state["capture_id"]))
        try:
            win32event.SetEvent(handle)
        finally:
            handle.Close()
    except win32api.error:
        pass  # No waiting child.


class Handoff:
    """Process-local authorization, never restored or reissued by a new process."""

    def __init__(self, profile, state):
        self.profile = profile
        self.state = state
        self.path = slot(profile, state)
        self.info = self.pick = self.guard = self.ready = None
        self.interrupted = False

    def event(self, status, **fields):
        try:
            with self.path.with_suffix(".jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"utc": now(), "status": status, **fields}) + "\n")
        except OSError as exc:
            print(f"[CHECK] Cannot save transition detail: {exc}")

    def boundary(self, checkpoint, *, interrupted=False):
        """Called only between complete input sequences, never by a keyboard hook."""
        if self.info:
            return True
        count = len(checkpoint)
        if count == len(checkpoint.pairs):
            try:
                if claim(self.path, {"closed": True}):
                    protocol.mark("preview_closed")
                    return False
            except OSError:
                return False  # Optional shortcuts cannot break an ordinary scan.
        try:
            pick = protocol.read(self.path, {})
            if not pick or pick.get("closed"):
                return False
            verify_pick(pick, self.state, count)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            # A malformed or stale intent cannot stop an unrelated discovery.
            self.event("unavailable", reason=type(exc).__name__)
            return False
        import win32event
        self.ready = win32event.CreateEvent(None, True, False, _name(self.state["capture_id"]))
        self.pick = pick
        self.interrupted = interrupted
        self.info = dict(ref=reference(pick), boundary=count, utc=now(), interrupted=interrupted)
        self.state["handoff"] = self.info
        self.event("boundary", **self.info)
        protocol.mark("early_boundary")
        return True

    def close_exchange(self, nav):
        from scan_pause import FocusLost
        from game_helper_functions import ActionFailedException
        try:
            protocol.mark("closing_exchange")
            nav.close_for_handoff()
            protocol.mark("close_sequence_ended")
        except (FocusLost, ActionFailedException, OSError):
            self.interrupted = self.info["interrupted"] = True
            self.event("interrupted")

    def wait(self):
        import session
        import win32event
        import scan_pause
        handles = [self.ready, scan_pause.cancel_handle, session.scan_stop(),
                   session.scan_owner(), session.scan_owner("POM_ANALYSIS_PID")]
        result = win32event.WaitForMultipleObjects([h for h in handles if h is not None],
                                                   False, win32event.INFINITE)
        # Cancel wins even if the watcher committed in the same instant.
        scan_pause.check_cancel()
        if result != win32event.WAIT_OBJECT_0 or session.scan_stopping() or session.analysis_unavailable():
            raise ValueError("Desk or watcher stopped.")

    def focused(self, shared, original):
        self.wait()
        prior = self.state["last_scan_id"]
        session = self.state["session"]
        if (protocol.ready(shared, self.state["league"]) != self.state["service"]
                or protocol.read(shared / "run_state.json") != self.state):
            raise ValueError("Discovery or OCR changed. Start a new scan.")
        request = planner.prepare(original["baseline"], prior, (), self.pick["item"]["candidate"],
                                  preview_ref=self.info["ref"])
        import scan_pause
        scan_pause.check_cancel()
        config = planner.bind(self.profile, shared, session, prior + 1, request, handoff=self.info)
        return config, request

    def close(self):
        if not self.info and self.state.get("phase") == "aborted":
            try:
                pick = protocol.read(self.path, {})
                if pick.get("capture_id") == self.state["capture_id"]:
                    import scan_pause
                    self.event("cancelled" if scan_pause.cancel_requested() else "interrupted",
                               reason="before_boundary")
            except (ValueError, OSError):
                pass
        if self.guard:
            self.guard.close()
        if self.ready:
            self.ready.Close()
