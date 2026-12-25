"""Read-only child process for a single desk capture or completed focused check."""
from datetime import datetime, timezone
from hashlib import sha256
import os
from multiprocessing import parent_process
import time

import arbitrage_opportunity as engine
from ascan_settings import ROOT, verify_league
import discovery_coverage as coverage
from exchange_digits import DigitReader
import preview_engine
import scan_planner as planner
import scan_protocol as protocol


class _Pixels:
    """Keep only this scan's decoded originals. Never trust a changed image."""

    def __init__(self):
        self.reader = DigitReader()
        self.checked = {}

    def read(self, path):
        before = sha256(path.read_bytes()).digest()
        previous = self.checked.get(path)
        if previous and previous[0] == before:
            return previous[1]
        levels = self.reader.read(path)
        if before != sha256(path.read_bytes()).digest():
            raise ValueError("Image changed during validation")
        self.checked[path] = (before, levels)
        return levels


def _current(profile, shared, state):
    if (
        protocol.read(shared / "run_state.json") != state
        or protocol.orphaned(shared, state)
        or verify_league(profile, shared)["league"] != state["league"]
        or protocol.service_id(shared, state["league"]) != state["service"]
    ):
        raise ValueError("Capture superseded or offline")
    config, request = planner.resolve(profile, shared, state)
    if (
        request["policy"] != planner.POLICY
        or protocol.pairs(config) != state["pairs"]
        or state.get("trade_limits") != config.get("trade_limits")
    ):
        raise ValueError("Scan request changed")
    return config, request


def _stamp(path):
    try:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        return None


def _manifest(shared, state, plan):
    prefix = f"scan_{state['last_scan_id']:06d}_"
    files = {}
    with os.scandir(shared / "completed") as entries:
        for entry in entries:
            if entry.name.startswith(prefix) and entry.name.endswith((".json", ".png")):
                stat = entry.stat()
                files[entry.name] = stat.st_size, stat.st_mtime_ns
    ready = {name[:-5] for name in files if name.endswith(".json") and name[:-5] + ".png" in files}
    return ready, (files, _stamp(shared / "market_data.csv"), _stamp(plan.with_suffix(".omissions.json")))


def _inputs(profile, request, state):
    wallet = protocol.read(profile / "my_currency.json")
    if not wallet or any(type(n) is not int or n < 0 for n in wallet.values()):
        raise ValueError("Invalid balance")
    gold, pending, held = engine.funding_snapshot(profile, state, wallet)
    fees = protocol.read(ROOT / "currency_gold_lookup.json")
    return dict(
        request=request,
        wallet=wallet,
        pending=pending,
        held=held,
        gold={k: gold[k] for k in ("session", "balance")},
        fees={k: fees.get(k) for pair in request["pairs"] for k in pair},
    )


class Discovery:
    """Coalesce arrivals into one immutable input. A slow pass cannot outrun newer evidence."""

    def __init__(self, profile, shared, state):
        self.profile, self.shared, self.state = profile, shared, state
        self.plan = planner.path(profile, state["session"], state["last_scan_id"])
        self.reader = _Pixels()
        self.previous = None
        self.accepted = {}

    def _snapshot(self):
        _, request = _current(self.profile, self.shared, self.state)
        if not planner.discovery(request):
            raise ValueError("No discovery")
        ready, stamp = _manifest(self.shared, self.state, self.plan)
        return ready, stamp, _inputs(self.profile, request, self.state)

    def _check(self, rows, scan, shared, league, **kwargs):
        path = shared / "completed" / (rows.lot_id.iloc[0] + ".json")
        meta = protocol.read(path)
        if any(meta.get(k) != self.state[k] for k in ("capture_id", "service")):
            raise ValueError("Different capture or OCR service")
        engine.check_captures(rows, scan, shared, league, **kwargs)

    def update(self, publish):
        snapshot = self._snapshot()
        if snapshot == self.previous:
            return
        ready, stamp, inputs = snapshot
        if self.previous:
            # Let an independent earlier preview remain visible during additions.
            # Withhold on revised capital, source replacement or vanished lots.
            old, old_stamp, old_inputs = self.previous
            if (
                inputs != old_inputs
                or not old < ready
                or old_stamp[2] != stamp[2]
                or any(stamp[0].get(k) != v for k, v in old_stamp[0].items())
            ):
                publish(None)
        self.previous = None
        if not ready:
            return
        frame = engine.load_and_filter_data(self.shared / "market_data.csv", self.state["last_scan_id"])
        if frame is None:
            publish(None)
            return
        evidence, rows = coverage.inspect(
            frame,
            self.state,
            None,
            self.shared,
            self._check,
            self.reader,
            discovery_plan=self.plan,
            arriving=ready,
        )
        verified = datetime.now(timezone.utc).isoformat()
        result = preview_engine.discovery(rows, inputs, evidence)
        if snapshot != self._snapshot():
            publish(None)
            return
        result["verified_utc"] = verified
        # First local acceptance of this exact depth, not the laptop's OCR clock.
        self.accepted = {
            (m["lot_id"], m["depth"]): self.accepted.get((m["lot_id"], m["depth"]), verified)
            for m in evidence["markets"]
            if m["status"] == "verified"
        }
        for item in result["items"]:
            for book in item["books"]:
                book["verified_utc"] = self.accepted[book["lot_id"], book["depth"]]
        publish(result)
        # A sharing violation can temporarily hide an otherwise complete
        # file. A stable directory timestamp alone cannot resolve that.
        if not any(
            m["lot_id"] in ready
            and m["status"] == "excluded"
            and m["reason"] in ("Capture missing", "No OCR rows", "Invalid market rows")
            for m in evidence["markets"]
        ):
            self.previous = snapshot


def _origin(profile, session, request):
    """Only follow same-desk saved plans. A tracker recheck starts a different history."""
    while request["mode"] == "refresh" and not request.get("recheck"):
        ref = request.get("discovery_ref")
        number = ref["scan_id"] if ref else request["previous"]
        if number > request["previous"]:
            raise ValueError("Future source")
        file = planner.path(profile, session, number)
        prior = planner.snapshot(profile, session, number)
        record = protocol.read(file.with_suffix(".result.json"))
        if (
            record["session"] != session
            or record["scan_id"] != number
            or record["plan"]["mode"] != prior["mode"]
            or record.get("problem")
        ):
            raise ValueError("Unrelated prior decision")
        if planner.discovery(prior):
            if request["selected"] not in record["plan"]["candidates"]:
                raise ValueError("Original candidate changed")
            saved = protocol.read(file.with_suffix(".coverage.json"))
            usable = planner.normalize(coverage.usable_pairs(saved))
            if (
                saved["session"] != session
                or saved["scan_id"] != number
                or saved["status"] not in ("complete", "partial")
                or (saved["status"] == "partial" and record.get("coverage") != saved)
                or [m["pair"] for m in saved["markets"]] != prior["pairs"]
                or any(not planner.dependencies(c) <= usable for c in record["plan"]["candidates"])
            ):
                raise ValueError("Incomplete discovery source")
            return record
        if ref or request["selected"] not in record["plan"]["candidates"]:
            break
        request = prior
    raise ValueError("No original discovery")


def shelf(profile, shared, state, timestamp):
    config, request = _current(profile, shared, state)
    session, scan = state["session"], state["last_scan_id"]
    plan = planner.path(profile, session, scan)
    done = coverage.terminal(shared, state, config, state["league"], request)
    original = _origin(profile, session, request)
    inputs = protocol.read(plan.with_suffix(".input.json"))
    result = protocol.read(plan.with_suffix(".result.json"))
    if (
        inputs["request"] != request
        or result["timestamp"] != timestamp
        or result != protocol.read(shared / "arbitrage_alert.json")
    ):
        raise ValueError("Superseded refresh")
    frame = engine.load_and_filter_data(shared / "market_data.csv", scan)
    evidence, rows = coverage.inspect(frame, state, done, shared, engine.check_captures, DigitReader())
    if evidence != protocol.read(plan.with_suffix(".coverage.json")):
        raise ValueError("Refresh evidence changed")
    value = preview_engine.reassess(original, result, rows, inputs, evidence)
    if (
        _current(profile, shared, state) != (config, request)
        or protocol.read(shared / "arbitrage_alert.json") != result
        or protocol.read(shared / "ocr_complete.json") != done
    ):
        raise ValueError("Refresh replaced during assessment")
    return value


def serve(pipe, profile, shared, state, timestamp):
    """No backlog. Ignore transient file races and retry unfinished OCR."""
    retryable = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError)
    task = None
    last_error = None
    parent = parent_process()
    while parent is None or parent.is_alive():
        try:
            if timestamp:
                request = planner.snapshot(profile, state["session"], state["last_scan_id"])
                if request.get("recheck") or request["mode"] != "refresh":
                    break
                value = shelf(profile, shared, state, timestamp)
                pipe.send(value)
                break
            if task is None:
                request = planner.snapshot(profile, state["session"], state["last_scan_id"])
                if not planner.discovery(request):
                    break
                task = Discovery(profile, shared, state)
            task.update(pipe.send)
            last_error = None
        except retryable as error:
            if str(error) != last_error:
                print(f"[PREVIEW] Waiting for verified inputs ({error})", flush=True)
                last_error = str(error)
            pipe.send(None)
            if task:
                task.previous = None
        time.sleep(1)
    pipe.send("done")
