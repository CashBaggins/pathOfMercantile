"""Opt-in integrated acceptance. Native crops only, no game, GUI, recording or reviewed result input."""
from contextlib import closing, redirect_stdout
import csv
from datetime import datetime
import gzip
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from execution_shadow import Shadow, shifted
from execution_lifecycle import interpret


@skipUnless(os.getenv("EXECUTION_REPLAY_CASE"), "optional historical session")
class IdentityControls(TestCase):
    def test_media_identity_is_never_a_live_recorder(self):
        folder = Path(os.environ["EXECUTION_REPLAY_CASE"]).parent
        case = json.loads((folder / "raw-report.json").read_bytes())
        end = max(r["at"] for r in case["evidence"])
        raw = dict(case, recorder_sessions=True)
        self.assertIsNone(interpret(raw, end)["totals"])
        telemetry = [r for r in raw["evidence"] if r["source"] != "order_cards"]
        original = interpret(dict(raw, evidence=telemetry), end)
        self.assertFalse(original["orders"])
        self.assertIsNone(original["totals"])

        # Simulate the acquisition contract only. The real archive has a
        # different recorder identity and must stay separate in production.
        session = raw["forecast"]["gold_read"]["session"]
        paired = [
            dict(r, facts=dict(r["facts"], session=session))
            if r["source"] == "order_cards" and r["kind"] in ("card", "panel")
            else r
            for r in raw["evidence"]
        ]
        equivalent = interpret(dict(raw, evidence=paired), end)
        reviewed = interpret(case, end)
        self.assertIsNotNone(equivalent["totals"])
        self.assertEqual(equivalent["totals"], reviewed["totals"])
        self.assertEqual(equivalent["bounds"], reviewed["bounds"])
        no_bag = [
            dict(r, facts=dict(r["facts"], bag=None)) if r["kind"] == "context" else r for r in paired
        ]
        pending = interpret(dict(raw, evidence=no_bag), end)
        self.assertIsNone(pending["totals"])
        self.assertTrue(pending["orders"])


def feed(profile, src, recorder):
    """Re-run the whole guarded panel at native geometry. The saved cards are never fed back."""
    from order_cards import archive
    from order_cards.reader import Reader

    reader = Reader(os.environ["ORDER_CARD_CONTROLS"])
    stream = profile / "exchange.sqlite3"
    # Closed, standalone test fixture only. Preserve the mapped drive letter.
    # Resolving it to a UNC authority produces an invalid Windows SQLite URI.
    uri = src.absolute().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(stream)) as out, out:
        source.row_factory = sqlite3.Row
        out.execute(
            "CREATE TABLE events(seq INTEGER PRIMARY KEY,session TEXT,at TEXT,kind TEXT,body TEXT)"
        )
        for seq, session, at, kind, meta in source.execute(
            "SELECT seq,session,at,kind,meta FROM events ORDER BY seq"
        ):
            assert session == recorder and kind == "panel"
            sample = json.loads(meta)
            sample["pixels"] = archive.pixels(source, sample["digest"])
            packet = reader.read(sample, session=session)
            out.execute(
                "INSERT INTO events VALUES(?,?,?,?,?)", (seq, session, at, kind, json.dumps(packet))
            )
    return stream


def replay_gold(db, r, folder, repeats, lock, warm, points=None):
    """No future-looking labels. Simulated repeats at the original context transitions.

    The native archive kept changes, not all consecutive identical prints.
    The first crop predates the exchange visit. Holding it through the first
    unreadable interval is a simulation, not independent historical evidence.
    """
    import campaign_gold as gold
    from PIL import Image
    from wallet_reader import read_balance

    from execution_sources import stamp as stamp_utc

    # Preserve independent bag observations at their original recorder ticks.
    traces = {stamp_utc(s["start"]): json.loads(s["trace"]) for s in points or () if s.get("trace")}
    frames = {}
    names = set(json.loads((folder / "sequence.json").read_bytes())["sequence"])
    with (folder.parent / "replay.csv").open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if row["file"] in names:
                with Image.open(folder / row["file"]) as image:
                    frames[row["utc"]] = read_balance(image.convert("RGB"))
    timeline = sorted(
        (e["facts"] for e in r["evidence"] if e["kind"] == "context"), key=lambda e: e["start"]
    )
    session = timeline[0]["session"]
    gold.initialize(db)

    def dt(s):
        return datetime.fromisoformat(s).timestamp()

    with patch("gold_sessions.uuid4", return_value=SimpleNamespace(hex=session)):
        recorder = gold.Session(db, dt(timeline[0]["start"]))
    ledger = gold.Ledger(db, session, recorder=recorder)
    if warm:
        # The actual pre-alert recorder had an older confirmed balance.
        # Simulate its restart contract without importing a fee or a fill.
        previous = r["forecast"]["gold_read"]
        ledger.previous = previous["balance"], (None, None, None), previous["confirmed_utc"]
        ledger.interrupt()
    seen = gold.WalletSightings()
    if lock:
        lock.execute("BEGIN")
        lock.execute("SELECT * FROM gold_sessions").fetchall()
    emitted = set()
    for row in timeline:
        at = row["start"]
        zone = SimpleNamespace(code=row["area"], scene=row["scene"], level=None)
        mode = row["wallet_state"]
        stamp = max((t for t in frames if t <= at), default=None)
        if (
            mode in ("visible", "unreadable")
            and row["focus"] == "foreground"
            and stamp
            and (repeats or stamp not in emitted)
        ):
            value = frames[stamp]
            emitted.add(stamp)
        else:
            value = None
        if value is not None:
            mode = "visible"
            ok = ledger.sample(value, (zone.code, zone.scene, 1), at)
        else:
            if mode == "visible":
                mode = "unreadable"
            ledger.interrupt()
            ok = False
        trace = seen.observe(mode, at, value, None, 1, ok, False)
        recorded = recorder.update(
            dt(at),
            row["focus"],
            mode,
            zone,
            ok,
            panel=row["panel"],
            trace={**traces.get(at, {}), "gold_v1": trace},
        )
        assert recorded
    return recorder


def exercise(root, fixture, stream, repeats, *, contention=False, warm=False, points=None):
    r = fixture["original"]
    now = fixture["through"]
    plans = root / "live" / "plans"
    plans.mkdir(parents=True)
    for name, data in fixture["plans"].items():
        assert Path(name).name == name
        (plans / name).write_text(json.dumps(data), encoding="utf8")
    rows = [e["facts"]["row"] for e in r["evidence"] if e["source"] == "wealth_log"]
    with (root / "live" / "wealth_log.csv").open("w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, sorted(set().union(*(a.keys() for a in rows))))
        w.writeheader()
        w.writerows(rows)
    path = root / "observations.sqlite3"
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(path)) as lock, redirect_stdout(
        StringIO()
    ):
        recorder = replay_gold(
            db,
            r,
            Path(os.environ["PRIVATE_GOLD_CASES"]),
            repeats,
            lock if contention else None,
            warm,
            points,
        )
        with Shadow(root, now=shifted(now, -180), stream=stream) as worker:
            with worker.j.db:
                worker.j.db.execute(
                    "INSERT INTO settings VALUES('sequence',?)", (str(fixture["events"][0]["seq"] - 1),)
                )
            initial = worker.tick(now)
            assert worker.health["last_sequence"] == fixture["events"][-1]["seq"]
            if contention:
                assert (
                    recorder.writer.queue and not db.execute("SELECT count(*) FROM wallet").fetchone()[0]
                )
                assert next(iter(initial.values()))["support"]["personal_orders"]
                lock.rollback()
            finished = recorder.finish(timeout=4)
            assert finished
            after = worker.tick(shifted(now, 5))
            final = worker.tick(shifted(now, 36), final=True)
            assert not worker.errors, worker.errors
            assert not (root / "live" / "executed_trades.csv").exists()
            return [next(iter(x.values())) for x in (initial, after, final)], db.execute(
                "SELECT balance,net,visibility,observed_utc FROM wallet ORDER BY rowid"
            ).fetchall()


@skipUnless(
    all(
        os.getenv(k)
        for k in (
            "EXECUTION_NATIVE_PANELS",
            "EXECUTION_RECOVERY_CASE",
            "ORDER_CARD_CONTROLS",
            "PRIVATE_GOLD_CASES",
        )
    ),
    "optional paired native capture sets",
)
class NativeAcceptance(TestCase):
    def test_native_packets_with_and_without_simulated_repeats(self):
        with gzip.open(os.environ["EXECUTION_RECOVERY_CASE"], "rt", encoding="utf8") as f:
            fixture = json.load(f)
        root = Path(self.enterContext(TemporaryDirectory()))
        stream = feed(root, Path(os.environ["EXECUTION_NATIVE_PANELS"]), fixture["events"][0]["session"])
        with closing(sqlite3.connect(stream)) as db:
            raw = db.execute("SELECT seq,body FROM events ORDER BY seq").fetchall()
        self.assertEqual(len(raw), len(fixture["events"]))
        for (seq, body), event in zip(raw, fixture["events"]):
            self.assertEqual(seq, event["seq"])
            for field in ("cards", "gaps", "digest"):
                self.assertEqual(json.loads(body)[field], event["packet"][field])
        for name, repeats, locked in [
            ("single", False, False),
            ("repeated", True, False),
            ("warm", True, False),
            ("locked", True, True),
        ]:
            with self.subTest(name=name):
                warm = name == "warm"
                views, gold = exercise(
                    root / name, fixture, stream, repeats, contention=locked, warm=warm
                )
                v = views[-1]
                history = (root / name / "live" / "execution-shadow" / "Journal.md").read_text(
                    encoding="utf8"
                )
                self.assertEqual(
                    history.count("completed card seen"), len(v["support"]["personal_orders"])
                )
                self.assertNotIn("outstanding orders", history)
                self.assertIsNone(v["totals"])
                self.assertIsNone(v["performance"]["actual"])
                self.assertEqual(v["support"]["conversions"], "supported_conversions")
                if not repeats:
                    self.assertFalse(gold)
                    self.assertNotIn("Verified posting debits", history)
                    self.assertNotIn("Provisional trading benchmark", history)
                    self.assertIsNone(v["support"]["verified_net_gold"])
                else:
                    self.assertIn("Provisional trading benchmark", history)
                    self.assertIn("Verified posting debits", history)
                    self.assertEqual(
                        [x[1] for x in gold],
                        [
                            gold[0][0] - fixture["original"]["forecast"]["gold_read"]["balance"]
                            if warm
                            else None,
                            *[-o["fee"] for o in fixture["original"]["forecast"]["best_loop"]["orders"]],
                        ],
                    )
                    if locked:
                        self.assertIsNone(views[0]["support"]["verified_net_gold"])
                    if warm:
                        self.assertEqual(len(v["support"]["unassigned_gold_ids"]), 1)
                        self.assertEqual(gold[0][2], "interrupted")
                    for view in views[1:]:
                        result = view["performance"]["supported_result"]
                        self.assertEqual(result["verified_net_gold"], gold[0][0] - gold[-1][0])
                        self.assertAlmostEqual(
                            result["benchmark_div_per_million"],
                            fixture["original"]["forecast"]["best_loop"]["efficiency"],
                        )
                        self.assertFalse(any("unsupported operand" in s for s in view["issues"]))
                    self.assertEqual(views[1]["support"], v["support"])
