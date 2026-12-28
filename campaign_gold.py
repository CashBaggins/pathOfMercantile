"""Opt-in, foreground-only wallet observer. No game input or market dependencies."""
import argparse
from hashlib import blake2b
import json
from collections import deque
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ascan_settings import PROFILE, get_settings
from gold_sessions import Session, install, periods, add_lifetime, show_summary
from gold_activities import activity, show
import gameplay_log
import gold_persistence
import review_jobs
from wallet_reader import BOX, has_wallet_icon, read_balance

DB = PROFILE / "observations.sqlite3"
STOP_EVENT = r"Local\PathOfMercantileWalletStop"


class Context:
    """Preserve area entry identity and selected milestones between recorder ticks."""

    def __init__(self, path, since=0):
        self.path = path
        self.since = since
        self.pid = None
        self.watch = gameplay_log.character()
        self.playthrough = os.getenv("POM_PLAYTHROUGH", "").strip()[:80]
        self.seed = None
        self.pending = []
        self.offset = self.identity = None
        self.code = self.scene = ""
        self.level = None
        self.crossings = deque(maxlen=64)
        self.revision = 0
        self.partial = b""
        self.instance_hint = None

    def consume(self, line):
        event, self.instance_hint = gameplay_log.parse_next(
            line, self.watch, self.pid, self.instance_hint
        )
        if event and "utc" in event and datetime.fromisoformat(event["utc"]).timestamp() >= self.since:
            self.pending.append(event)
        if event and event["kind"] == "login":
            self.clear_zone()
        elif event and event["kind"] == "entry":
            self.seed = event["seed"]
            self.level = event["level"]
            self.code = event["area"]
            self.crossings.append((self.code, self.level))
            self.scene = ""
            self.revision += 1
        elif match := gameplay_log.SCENE.match(line):
            if self.pid and match[3] != str(self.pid).encode():
                return
            scene = match[4].decode("utf-8", errors="replace")
            if scene != self.scene:
                self.revision += 1
                if scene == "(null)":
                    self.scene = ""
                else:
                    self.scene = scene

    def trace(self, panels, resolution=None):
        data = dict(version=1, watch=self.watch, seed=self.seed, panels=panels,
                    log=self.offset is not None, resolution=resolution)
        if self.playthrough:
            data["playthrough"] = self.playthrough
        if self.pending:
            data["events"], self.pending = self.pending, []
        return data

    def clear_zone(self):
        self.instance_hint = None
        self.code = self.scene = ""
        self.level = self.seed = None
        self.crossings.clear()
        self.revision += 1

    def _continues(self, src, stat):
        if self.identity != stat.st_ino or self.offset is None or stat.st_size < self.offset:
            return False
        # A truncate and refill can pass the size check. Verify only bytes
        # that would participate in a line or ID pair across this read.
        carry = self.partial or b""
        if self.instance_hint:
            carry = self.instance_hint.line + b"\n" + carry
        if not carry:
            return True
        if self.offset > len(carry):
            carry = b"\n" + carry
        src.seek(self.offset - len(carry))
        return src.read(len(carry)) == carry

    def poll(self):
        try:
            with self.path.open("rb") as src:
                stat = os.fstat(src.fileno())
                if not self._continues(src, stat):
                    self.offset = max(0, stat.st_size - 65536)
                    self.identity = stat.st_ino
                    self.partial = b""
                    if self.offset:
                        src.seek(self.offset - 1)
                        if src.read(1) != b"\n":
                            self.partial = None  # discard a clipped first line
                    self.clear_zone()
                src.seek(self.offset)
                block = src.read(65536)
                self.offset = src.tell()
                if self.partial is None:
                    _, newline, block = block.partition(b"\n")
                    if not newline:
                        return self.code, self.scene, self.revision
                    self.partial = b""
                lines = (self.partial + block).split(b"\n")
                self.partial = lines.pop()
                for line in lines:
                    self.consume(line)
                if len(self.partial) > 2048:
                    self.partial = self.instance_hint = None
        except OSError:
            if self.offset is not None:
                self.identity = self.offset = None
                self.partial = b""
                self.clear_zone()
        return self.code, self.scene, self.revision


def initialize(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS wallet (
        id TEXT PRIMARY KEY, segment TEXT NOT NULL, observed_utc TEXT NOT NULL,
        balance INTEGER NOT NULL, previous_utc TEXT, net INTEGER,
        area TEXT, scene TEXT, context TEXT NOT NULL, visibility TEXT NOT NULL)"""
    )
    columns = {row[1] for row in db.execute("PRAGMA table_info(wallet)")}
    with db:
        if "area_level" not in columns:
            db.execute("ALTER TABLE wallet ADD COLUMN area_level INTEGER")
        if "crossed_areas" not in columns:
            db.execute("ALTER TABLE wallet ADD COLUMN crossed_areas TEXT")

    install(db)


class Ledger:
    """Three matching samples establish a reading. Interruptions discard partial samples only."""

    def __init__(self, db, session_id=None, *, recorder=None):
        self.db = db
        self.recorder = recorder
        self.log = getattr(getattr(recorder, "writer", None), "log", None)
        self.reset()
        if session_id is not None:
            self.segment = session_id
            last = recorder.previous_wallet if recorder is not None else db.execute(
                """SELECT balance,area,scene,observed_utc FROM gold_events
                   WHERE session=? ORDER BY seq DESC LIMIT 1""", (session_id,)
            ).fetchone()
            if last:
                self.previous = last[0], (last[1], last[2], None), last[3]
                self.interrupt()

    def reset(self):
        self.segment = uuid4().hex
        self.previous = self.candidate = None
        self.hidden = self.interrupted = False
        self.count = 0

    def interrupt(self):
        self.sample(None, None, None)
        self.interrupted = True

    def sample(self, value, zone, stamp, *, level=None, crossings=()):
        if value is None:
            self.hidden = True
            self.candidate = None
            self.count = 0
            return
        if (value, zone) != self.candidate:
            self.candidate = value, zone
            self.count = 0
        self.count += 1
        if self.count < 3:
            return
        code, scene, _ = zone
        old = self.previous
        if old is None or value != old[0] or zone != old[1] or self.hidden:
            net = value - old[0] if old else None
            visibility = "initial" if not old else ("gap" if self.hidden else "visible")
            if old and self.interrupted:
                visibility = "interrupted"
            category = activity(code) if not old or zone == old[1] else "mixed"
            entry = (
                uuid4().hex, self.segment, stamp, value, old[2] if old else None, net,
                code, scene, category, visibility, level,
                json.dumps(list(crossings)) if old else "[]",
            )
            if self.recorder is None:  # Standalone historical import or test.
                with self.db:
                    self.db.execute(gold_persistence.WALLET, entry)
            else:
                self.recorder.wallet = entry
            (self.log or print)(stamp, value, net, category, scene, visibility, flush=True)
        self.previous = value, zone, stamp
        self.hidden = self.interrupted = False
        return True


_WALLET_BANDS = bytes((v >= 145) + (v >= 174) + (v >= 230) for v in range(256))


def wallet_failure_signature(rgb):
    """Ignore low-contrast background changes in the inventory number strip."""
    digest = blake2b(digest_size=12)
    for y in range(20, 46):
        start = y * BOX[2] * 3
        digest.update(rgb[start+38*3:start+138*3].translate(_WALLET_BANDS))
    return digest.digest()


class WalletSightings:
    """Small per-run source evidence, independent of a confirmed wallet change.

    Keep the actual first, second and confirmation time. Freeze the record
    across stable ticks. On an edge the preceding sample time closes the
    interval, without creating one database row per frame or per heartbeat.
    """

    def __init__(self):
        self.last = self.key = self.record = None

    def observe(self, visibility, stamp, value, rejected, revision, confirmed, interrupted):
        if visibility not in ("visible", "unreadable"):
            prior = self.last
            self.last = self.key = self.record = None
            if prior:
                return {"state": "lost", "last": prior, "reason": visibility}
            return None
        # The activity heading can arrive late, change during a hover or
        # never be readable. Only a guarded wallet crop is needed here.
        key = (revision, value, rejected)
        if interrupted or key != self.key:
            start = self.last if self.key is not None and self.key[0] == revision else None
            self.key = key
            self.record = dict(state="seen" if value is not None else "unreadable",
                               first=stamp, at=stamp, n=1, value=value)
            if rejected:
                self.record["print"] = rejected.hex()
            if start and not interrupted:
                self.record["previous"] = start
        elif self.record["n"] < 3:
            self.record = dict(self.record, at=stamp, n=self.record["n"] + 1)
        if confirmed and self.record["state"] == "seen":
            self.record = dict(self.record, state="confirmed", at=stamp)
        self.last = stamp
        return self.record


def wallet_delay(visibility, sighting, exchange, default):
    """Retry a transient flash promptly, then return to ordinary guarded polling."""
    if visibility == "visible" or (visibility == "unreadable" and sighting
                                    and sighting["n"] < 3):
        return min(default, .08)
    return min(default, .10) if exchange else default


@contextmanager
def inventory_points(session_id):
    service = None
    try:
        from inventory_probe import optional
        service = optional(PROFILE, session_id)
    except Exception as exc:
        print(f"Extra inventory points unavailable ({type(exc).__name__}).", flush=True)
    try:
        yield service
    finally:
        if service:
            try:
                service.close()
            except Exception as exc:
                print(f"Inventory probe close failed ({type(exc).__name__}).", flush=True)


@contextmanager
def inventory_hint(expected_pid, extra):
    pilot = None
    # A missing preference enables the combined recorder. Malformed explicit
    # values fail closed, as do an unpinned game and either disabled producer.
    if (expected_pid > 0 and extra is not None
            and os.getenv("POM_CAPTURE_EVIDENCE") != "0"
            and os.getenv("POM_INVENTORY_PROBE") != "0"
            and os.getenv("POM_INVENTORY_HINT_PILOT", "1") == "1"):
        try:
            from inventory_hint import windows
            pilot = windows(expected_pid)
        except Exception:
            print("Inventory pilot unavailable. Ordinary observation continues.", flush=True)
    try:
        yield pilot
    finally:
        if pilot is not None:
            try:
                print(pilot.report(), flush=True)
            except Exception:
                pass  # an optional summary must not affect shutdown


@contextmanager
def final_points(session, inventory, extra, device=None):
    """Drain completed work only. No new capture, sleep or location inference."""
    try:
        yield
    finally:
        cutoff = time.time()
        if device is not None:
            try:
                session.retain_arrivals("device_v1", device.drain(final=True), cutoff=cutoff)
            except Exception as exc:
                print(f"Final device evidence unavailable ({type(exc).__name__}).", flush=True)
        if extra is not None:
            try:
                session.retain_arrivals("inventory_probe_v1", extra.finish_points(), cutoff=cutoff)
            except Exception as exc:
                print(f"Final inventory probe unavailable ({type(exc).__name__}).", flush=True)
        offers = getattr(extra, "offers", None)
        if offers is not None:
            try:
                session.retain_arrivals("npc_offers_v1", offers.drain(final=True), cutoff=cutoff)
            except Exception as exc:
                print(f"Final NPC evidence unavailable ({type(exc).__name__}).", flush=True)
        if inventory is not None:
            try:
                rows = inventory.take(None, None, None, None, "unknown")
                session.retain_arrivals("inventory_v1", rows, cutoff=cutoff)
            except Exception as exc:
                print(f"Final inventory feed unavailable ({type(exc).__name__}).", flush=True)


def observe(db, session, stop=None, merchant=None):
    log = getattr(session.writer, "log", print)
    import ctypes
    import mss
    import win32api
    import win32event
    import win32gui
    import win32process
    from PIL import Image
    from ascan import league_clock
    from ascan_settings import read_json
    from currency_status import CurrencyFeed
    from capture_evidence import Evidence
    from monitor_xp import BarSampler, progress
    from session import desktop_stop, signaled
    xp = BarSampler()
    try:
        from grind_reader import PlayProbe, FIELD, native
        play = PlayProbe()
        field_box = native(FIELD)
    except Exception as exc:
        log(f"Play signals unavailable. Gold tracking continues. {exc}", flush=True)
        play = None
    bag_feed = visible_since = visible_zone = None
    try:
        bag_feed = CurrencyFeed(PROFILE.name)
    except OSError as exc:
        log(f"Bag evidence unavailable. Gold tracking continues. {exc}", flush=True)
    inventory = None
    try:
        from inventory_feed import Recorder
        inventory = Recorder(PROFILE.name)
    except Exception as exc:
        log(f"Inventory evidence unavailable ({type(exc).__name__}).", flush=True)
    try:
        from activity_reader import Probe, signatures
        signatures()
        probe = Probe()
    except Exception as exc:
        log(f"Activity probes unavailable. Gold tracking continues. {exc}", flush=True)
        probe = None

    desktop = desktop_stop()
    expected_pid = int(os.environ.get("POM_DESKTOP_GAME", "0"))
    device = None
    device_counts = {}
    try:
        from device_capture import optional
        device = optional(session.id, expected_pid)
    except Exception as exc:
        log(f"Device copies unavailable ({type(exc).__name__}).", flush=True)
    config = read_json(PROFILE / "league.json")
    league_clock(config, datetime.now(timezone.utc))
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    context = Context(get_settings().client_log, session.start)
    ledger = Ledger(db, session.id, recorder=session)
    last_crop = last_value = game = game_pid = signature = None
    wallet_sightings = WalletSightings()
    rejected = "hidden"
    last_tick = next_zone_check = time.time()
    x, y, w, h = BOX
    log("Waiting for PoE 2 at 2560 x 1440. Alt-tab freely. End with Ctrl+C.", flush=True)
    with (mss.mss() as grabber, Evidence(PROFILE, "gold", session.id) as evidence,
          inventory_points(session.id) as extra,
          inventory_hint(expected_pid, extra) as pilot,
          final_points(session, inventory, extra, device)):
        offers = getattr(extra, "offers", None)
        if probe:
            probe.evidence = evidence

        def capture(rx, ry, width, height):
            # Same foreground and coverage checks as the wallet. No full frames.
            left, top = win32gui.ClientToScreen(hwnd, (rx, ry))
            if win32gui.GetForegroundWindow() != hwnd or any(
                win32gui.WindowFromPoint((left + dx, top + dy)) != hwnd
                for dx in (0, width // 2, width - 1)
                for dy in (0, height // 2, height - 1)
            ):
                return None
            patch = grabber.grab((left, top, left + width, top + height))
            return patch if win32gui.GetForegroundWindow() == hwnd else None

        def cursor():
            if (win32gui.GetForegroundWindow() != hwnd
                    or win32gui.ClientToScreen(hwnd, (0, 0)) != origin):
                raise RuntimeError("Inventory moved")
            px, py = win32api.GetCursorPos()
            return px-origin[0], py-origin[1]

        def clear(px, py):
            return win32gui.WindowFromPoint((origin[0]+px, origin[1]+py)) == hwnd

        def play_capture(*box):
            patch = capture(*box)
            if (box == field_box and extra is not None and visibility == "hidden"
                    and not panel and not interrupted and trace.get("log")
                    and activity(context.code) in ("map", "campaign area", "trial area", "unique map")):
                try:
                    at = extra.labels.observe(patch, capture)
                    if at:
                        trace["label_probe_v1"] = {"utc": at, "area": context.code, "seed": context.seed}
                except Exception:
                    trace["label_probe_v1"] = {"gap": "probe unavailable"}
            return patch

        def read_bar():
            strip = capture(760, 1416, 1040, 21)
            return progress(strip.rgb[1::3]) if strip is not None else None

        timing = session.writer.timing
        while stop is None or win32event.WaitForSingleObject(stop, 0) != 0:
            timing.tick()
            if desktop is not None and signaled(desktop):
                if merchant is not None:
                    merchant.game_ended = bool(game and signaled(game))
                return
            now = time.time()
            interrupted = now - last_tick > 3
            if interrupted:
                ledger.interrupt()
                visible_since = None
            last_tick = now
            if game and win32event.WaitForSingleObject(game, 0) == 0:
                if merchant is not None:
                    merchant.game_ended = True
                log("PoE closed. Ending session.")
                return
            previous_gold = ledger.previous
            focus, visibility, confirmed = "unobserved", "unknown", False
            sampled = None
            panel = map_gold = None
            hwnd = None
            resolution = None
            delay = 0.25
            try:
                hwnd = win32gui.FindWindow(None, "Path of Exile 2")
                if not hwnd:
                    visibility = "waiting"
                    continue
                pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                if expected_pid and pid != expected_pid:
                    continue
                if game_pid is None:
                    game = win32api.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
                    game_pid = pid
                    context.pid = pid
                if pid != game_pid:
                    continue
                if now >= next_zone_check or (device is not None and device.deferred):
                    context.poll()
                    next_zone_check = now + 0.5
                if win32gui.GetForegroundWindow() != hwnd:
                    focus = "background"
                    continue
                focus = "foreground"
                rect = win32gui.GetClientRect(hwnd)
                resolution = rect[2:]
                if rect != (0, 0, 2560, 1440):
                    visibility = "size"
                    continue
                left, top = win32gui.ClientToScreen(hwnd, (x, y))
                if win32gui.GetForegroundWindow() != hwnd or any(
                    win32gui.WindowFromPoint(point) != hwnd
                    for point in ((left, top), (left + w - 1, top + h - 1), (left + w // 2, top + h // 2))
                ):
                    visibility = "obscured"
                    continue
                timing.mark("guard")
                shot = grabber.grab((left, top, left + w, top + h))
                timing.mark("grab")
                if win32gui.GetForegroundWindow() != hwnd:
                    focus = "background"
                    continue
                stamp = datetime.now(timezone.utc)
                league_clock(config, stamp)
                sampled = stamp.isoformat()
                raw = shot.rgb
                if raw != last_crop:
                    crop = Image.frombytes("RGB", (w, h), raw)
                    signature = None
                    last_value = read_balance(crop)
                    if last_value is None:
                        rejected = "unreadable" if has_wallet_icon(crop) else "hidden"
                        if rejected == "unreadable":
                            signature = wallet_failure_signature(raw)
                    last_crop = raw
                timing.mark("decode")
                if last_value is None:
                    visibility = rejected
                    ledger.sample(None, None, None)
                else:
                    visibility = "visible"
                    confirmed = ledger.sample(
                        last_value,
                        context.poll(),
                        sampled,
                        level=context.level,
                        crossings=context.crossings,
                    )
                timing.mark("ledger")
                if visibility in ("visible", "unreadable"):
                    # Only when the coin was recognized. Never save a hidden UI.
                    evidence.record("wallet", (x, y), lambda: raw, last_value,
                                    at=sampled,
                                    reason="digits" if last_value is None else None,
                                    signature=signature)
                if probe:
                    try:
                        # The coin establishes inventory geometry even while
                        # the amount is unreadable. Never publish a bag or
                        # assign a wallet value from the heading alone.
                        panel, map_gold = probe.poll(
                            now, context, visibility in ("visible", "unreadable"), capture
                        )
                        if panel == "map" and visibility != "visible":
                            delay = .15
                    except (win32gui.error, mss.exception.ScreenShotError):
                        probe.reset()
                    except Exception as exc:
                        # Optional enrichment cannot stop the primary ledger.
                        log(f"Activity probes disabled for this run. {exc}", flush=True)
                        probe = None
            except (win32gui.error, mss.exception.ScreenShotError):
                visibility = "unknown"
            finally:
                timing.mark("panel" if sampled else "no_capture")
                if interrupted:
                    timing.count("tick_gaps")
                if visibility not in ("visible", "hidden", "unreadable"):
                    ledger.interrupt()
                    if probe:
                        probe.reset()
                bag = partial = None
                if visibility != "visible" or focus != "foreground":
                    visible_since = None
                elif bag_feed is not None:
                    if visible_since is None or visible_zone != context.revision:
                        visible_since, visible_zone = time.monotonic(), context.revision
                    try:
                        bag = bag_feed.fresh_bag(visible_since)
                        if bag is None and panel is None:
                            partial = bag_feed.fresh_items(visible_since)
                    except Exception as exc:
                        log(f"Bag feed paused. Gold tracking continues. {exc}", flush=True)
                        bag_feed = None
                trace = context.trace(probe is not None, resolution)
                sighting = wallet_sightings.observe(
                    visibility, sampled, last_value, signature, context.revision,
                    confirmed, interrupted,
                )
                if sighting:
                    trace["gold_v1"] = sighting
                if partial and bag_feed:
                    trace["bag_items"] = partial
                key = context.revision if focus == "foreground" and resolution == (2560, 1440) else None
                # Only the source saw the inventory at the recorded UTC instant.
                # A late point observation never becomes this tick's bag or totals.
                if bag_feed is not None:
                    try:
                        valid = not interrupted and visibility in ("visible", "hidden", "unreadable")
                        cells = bag_feed.take_cells(key if valid else None)
                        if cells:
                            trace["bag_cells"] = cells
                    except Exception as exc:
                        log(f"Skipping bag cell evidence. {exc}", flush=True)
                timing.mark("bag")
                if inventory is not None:
                    try:
                        guarded = (not interrupted and trace["log"] and
                                   visibility in ("visible", "hidden", "unreadable"))
                        points = inventory.take(key if guarded else None, context.code, context.seed,
                                                panel, visibility)
                        if points:
                            trace["inventory_v1"] = points
                    except Exception as exc:
                        log(f"Skipping inventory evidence ({type(exc).__name__}).", flush=True)
                timing.mark("inventory")
                offer_key = None
                if extra is not None:
                    try:
                        valid = not interrupted and key is not None
                        if valid and visibility in ("visible", "unreadable"):
                            origin = win32gui.ClientToScreen(hwnd, (0, 0))
                        rows = extra.poll(key if valid else None,
                                          context.code if trace["log"] else None,
                                          context.seed if trace["log"] else None,
                                          panel, visibility, trace.get("inventory_v1", ()),
                                          capture, cursor, clear)
                        if valid and visibility in ("visible", "unreadable"):
                            offer_key = key
                        if rows:
                            trace["inventory_probe_v1"] = rows
                    except Exception as exc:
                        trace["inventory_probe_v1"] = [dict(gap=type(exc).__name__,
                            utc=datetime.now(timezone.utc).isoformat())]
                if play is not None:
                    valid = context.code and visibility in ("visible", "hidden", "unreadable")
                    play_key = key if valid else None
                    try:
                        trace["play"] = play.poll(play_key, time.time(), play_capture)
                    except (win32gui.error, mss.exception.ScreenShotError):
                        play.reset()
                        trace["play"] = "unavailable"
                    except Exception as exc:
                        log(f"Play signals disabled. Gold tracking continues. {exc}", flush=True)
                        play = None
                try:
                    trace["xp_bar"] = xp.poll(key, time.time(), read_bar)
                except Exception as exc:
                    # Optional evidence must never take down gold or bag observation.
                    trace["xp_bar"] = None
                    log(f"XP strip unavailable: {exc}", flush=True)
                if offers is not None:
                    try:
                        rows = offers.drain()
                        if rows:
                            trace["npc_offers_v1"] = rows
                    except Exception as exc:
                        log(f"NPC evidence paused ({type(exc).__name__}).", flush=True)
                        offers = None
                timing.mark("probes")
                checkpoint = time.time()
                if sampled and checkpoint >= stamp.timestamp():
                    timing.duration("sample_to_checkpoint", checkpoint - stamp.timestamp())
                if device is not None:
                    try:
                        device.observe(trace, context, hwnd, checkpoint, focus, panel, interrupted)
                        # Sparse recorder-run counters. Diagnostics alone never
                        # create an item receipt or invalidate a prior selection.
                        if device.counts != device_counts:
                            trace["device_probe_v1"] = dict(device.counts)
                    except Exception as exc:
                        log(f"Device evidence paused ({type(exc).__name__}).", flush=True)
                        device = None
                timing.mark("device")
                saved = session.update(checkpoint, focus, visibility, context, confirmed,
                                       panel=panel, map_gold=map_gold, bag=bag, trace=trace, sampled=sampled)
                timing.mark("checkpoint")
                if device is not None:
                    if saved and "device_probe_v1" in trace:
                        device_counts = trace["device_probe_v1"]
                    if trace.get("device_v1"):
                        device.delivery(session.writer, trace["device_v1"], saved)
                if saved:
                    if confirmed:
                        context.crossings.clear()
                else:
                    # A bounded queue overflow is a real evidence gap. The next
                    # reading compares with the last retained balance only.
                    offer_key = None
                    ledger.previous = previous_gold
                    ledger.interrupt()
                    wallet_sightings = WalletSightings()
                if merchant is not None:
                    try:
                        merchant.poll(hwnd, game_pid,
                                      key is not None and visibility in ("visible","hidden","unreadable"),
                                      panel or ("inventory" if visibility in ("visible", "unreadable") else None),
                                      exchange_hint=getattr(probe, "candidate", None) == "exchange",
                                      selector_hint=getattr(probe, "selector_hint", None))
                    except Exception as exc:
                        log(f"Merchant evidence paused. Gold continues. {exc}",flush=True)
                        merchant = None
                # A hidden inventory or unreadable gold must not throttle
                # the guarded ticks used by a short exchange burst.
                exchange = focus == "foreground" and (
                    panel == "exchange" or getattr(probe, "candidate", None) == "exchange"
                )
                delay = wallet_delay(visibility, sighting, exchange, delay)
                if offers is not None:
                    # Spend only the normal post-tick idle budget. No shorter
                    # polling interval, new timer, or wait on the OCR worker.
                    before = time.monotonic()
                    try:
                        offers.sample(extra, offer_key, context.code if trace["log"] else None,
                                      context.seed if trace["log"] else None, panel,
                                      visibility, capture, cursor, clear, budget=delay,
                                      pressured=session.writer.pressured)
                    except Exception as exc:
                        log(f"NPC sampling paused ({type(exc).__name__}).", flush=True)
                        offers = None
                    if panel == "vendor":
                        delay = max(0., delay-(time.monotonic()-before))
                timing.mark("post")
                if pilot is None:
                    time.sleep(delay)
                else:
                    field_view = (panel == "map" or
                                  (panel is None and getattr(probe, "candidate", None) is None))
                    eligible = (field_view and visibility == "hidden" and key is not None
                                and not interrupted and game_pid == expected_pid and hwnd
                                and trace.get("log") and context.code)
                    pilot.wait(delay, hwnd, extra, capture, trace.get("inventory_probe_v1", ()),
                               eligible)


def launch_overlay():
    import subprocess
    import sys

    try:
        return subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("gold_monitor.py")),
                "--owner",
                str(os.getpid()),
            ],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError as exc:
        print("Could not launch overlay. Observation continues.", exc)


def save_review(session_id=""):
    path = review_jobs.run(DB, requested=session_id)
    print(f"Session review saved to {path}" if path else "No matching session found.", flush=True)


def start_recorder(db, start, resume_id, stopping, *, interrupted=False, background=False):
    """Bound each startup attempt. A locked schema must not terminate the launcher."""
    next_notice = 0
    while True:
        try:
            db.execute("PRAGMA busy_timeout=25")
            initialize(db)
            with review_jobs.transition(DB):
                return Session(db, start, resume_id, interrupted=interrupted, background=background)
        except sqlite3.OperationalError as exc:
            if not gold_persistence.busy(exc):
                raise
            db.rollback()
            if time.monotonic() >= next_notice:
                next_notice = time.monotonic() + 5
                gold_persistence.starting(DB, resume_id, start)
            if stopping():
                return None


def finish_recorder(db, session, characters, merchant):
    """Independent cleanup even if finalization or another observer fails."""
    try:
        saved = session.finish()
    finally:
        for label, service in (("Character history", characters), ("Merchant", merchant)):
            if service is not None:
                try:
                    service.close()
                except Exception as exc:
                    print(f"{label} shutdown deferred. {exc}", flush=True)
    if not saved:
        print("Gold finalization pending. Check persistence status before resuming. "
              "The next recorder startup retries saved checkpoints.", flush=True)
        return
    try:
        review_jobs.launch(DB, session.id)
    except Exception as exc:
        print(f"Session saved. Could not launch report worker. {exc} "
              f"Retry with --review {session.id}.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--watch", action="store_true", help="Observe while PoE 2 is foreground until Ctrl+C"
    )
    modes.add_argument("--stop", action="store_true", help="Stop the running gold watcher and its widgets")
    parser.add_argument("--resume-session", metavar="ID",
                        help="With --watch, restore the latest stopped session after a reader reload")
    parser.add_argument("--recover-interrupted", action="store_true",
                        help="Allow the exact latest session to be unclosed after a recorder crash")
    modes.add_argument(
        "--activities", action="store_true", help="Summarize net gold by location and map level"
    )
    modes.add_argument("--review", nargs="?", const="", metavar="ID",
                       help="Write an offline activity review for the latest or specified session")
    modes.add_argument(
        "--summary", action="store_true", help="Report net and time across sessions and windows"
    )
    parser.add_argument("--no-overlay", action="store_true", help="Run the observer alone")
    args = parser.parse_args()
    if args.resume_session is not None and not args.watch:
        parser.error("--resume-session requires --watch")
    if args.recover_interrupted and not args.resume_session:
        parser.error("--recover-interrupted requires --watch --resume-session ID")
    if args.stop:
        if os.name != "nt":
            parser.error("Stopping the wallet observer requires Windows")
        import win32event
        import win32api
        import winerror

        try:
            stop = win32event.OpenEvent(0x0002, False, STOP_EVENT)  # EVENT_MODIFY_STATE
        except win32api.error as exc:
            if exc.winerror != winerror.ERROR_FILE_NOT_FOUND:
                raise
            return print("No gold watcher with a stop event found.")
        with closing(stop):
            win32event.SetEvent(stop)
        return print("Gold watcher stop requested.")
    if args.watch:
        if os.name != "nt":
            parser.error("Watching requires Windows")
        import win32event
        import win32api
        import winerror

        from session import GOLD
        _mutex = win32event.CreateMutex(None, False, GOLD)
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            parser.error("The wallet observer is already running")
        with (closing(win32event.CreateEvent(None, True, False, STOP_EVENT)) as stop,
              closing(sqlite3.connect(DB, timeout=.025)) as db):
            from session import desktop_stop, signaled
            parent = desktop_stop()

            def stopping():
                return (win32event.WaitForSingleObject(stop, 200) == 0 or
                        (parent is not None and signaled(parent)))

            session = start_recorder(db, time.time(), args.resume_session, stopping,
                                     interrupted=args.recover_interrupted, background=True)
            if session is None:
                return
            review_jobs.arm(DB, session.id)
            if os.environ.get("POM_RECORDER_RECEIPT"):
                try:
                    from desktop_workers import receipt
                    receipt(session.id)
                except Exception as exc:
                    print(f"Recorder recovery link unavailable ({type(exc).__name__}).", flush=True)
            characters = None
            try:
                from character_history import Collector
                characters = Collector(DB.parent, get_settings().client_log, session.id, session.start).start()
            except Exception as exc:
                print(f"Character history unavailable. Gold continues. {type(exc).__name__}", flush=True)
            merchant = None
            try:
                try:
                    from merchant_capture.bridge import Bridge
                    # Derive all sidecar paths from this ledger. A disposable
                    # session must never send evidence to the default profile.
                    merchant = Bridge(DB.parent, session.id).start()
                except Exception as exc:
                    print(f"Merchant startup unavailable. Gold continues. {exc}",flush=True)
                if not args.no_overlay:
                    launch_overlay()
                observe(db, session, stop, merchant)
            except KeyboardInterrupt:
                print("Stopped.")
            finally:
                finish_recorder(db, session, characters, merchant)
    elif DB.exists():
        if args.review is not None:
            return save_review(args.review)
        from observation_snapshot import read_snapshot
        with read_snapshot(DB) as db:
            if args.summary:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='gold_sessions'").fetchone():
                    return print("Run --watch once to initialize session tracking.")
                from session_eligibility import assess
                now = datetime.now()
                result = periods(db, now, cohort=assess(db, DB.parent, until=now.timestamp()))
                add_lifetime(result, DB)
                return show_summary(result)
            if args.activities:
                return show(db)
            table = (
                "gold_events"
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='gold_events'").fetchone()
                else "wallet"
            )
            for row in db.execute(
                f"""SELECT observed_utc,balance,net,context,scene,visibility FROM {table}
                                   ORDER BY observed_utc DESC LIMIT 20"""
            ):
                print(*row)
    else:
        print("No readings yet. Run python campaign_gold.py --watch to start.")


if __name__ == "__main__":
    main()
