"""Offline book and desk fixtures. No game, capture process or shared folders."""
from threading import Event
import unittest
from unittest.mock import patch

import arbitrage_opportunity as arb
import preview_engine as engine
import preview_worker as worker
import scan_planner as planner
import scan_preview
import scan_protocol as protocol
import test_scan_planner as fixture
from test_scan_planner import A, C, D, E, SESSION


class Arrivals(unittest.TestCase):
    # The existing simulated desktop, fake pixels and temporary laptop CSV.
    poll = fixture.ManualScanTests.poll
    capture = fixture.ManualScanTests.capture
    finish = fixture.ManualScanTests.finish

    def setUp(self):
        fixture.ManualScanTests.setUp(self)
        self.enterContext(patch.object(worker, "DigitReader", return_value=self.reader))
        self.capture()
        self.path = self.root / "run_state.json"
        self.finished = protocol.read(self.path)
        self.state = dict(self.finished, phase="capturing")
        protocol.write(self.path, self.state)
        self.base = planner.path(self.root, SESSION, 0)
        self.lots = {}
        for i, pair in enumerate(self.state["pairs"]):
            f = self.root / "completed" / f"scan_000000_{i:03d}.json"
            self.lots[tuple(pair)] = f
            protocol.write(f, dict(protocol.read(f), capture_id=self.state["capture_id"], service="ocr"))
        self.unit = worker.Discovery(self.root, self.root, self.state)
        self.updates = []

    def advance(self):
        self.unit.update(self.updates.append)
        return self.updates[-1]

    def test_exact_match_and_no_writes_even_with_every_book(self):
        def files():
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

        before = files()
        first = self.advance()
        self.assertTrue(first["advisory"])
        self.assertEqual(first["usable"], 10)
        self.assertTrue(first["items"])
        self.assertNotIn("best_loop", first)
        self.assertNotIn("profitable", first)
        self.advance()
        self.assertEqual(len(self.updates), 1)
        self.assertEqual(files(), before)
        protocol.write(self.path, self.finished)
        actual = self.finish()
        self.assertEqual([x["candidate"] for x in first["items"]], actual["plan"]["candidates"])
        self.assertEqual([x["terms"] for x in first["items"]], actual["plan"]["previews"])
        self.assertFalse(actual["profitable"])

    def test_gapped_lots_slow_ocr_missing_mark_and_recovery(self):
        file = self.lots[D, A]
        late = file.with_suffix(".waiting")
        file.rename(late)
        first = self.advance()
        self.assertLess(first["usable"], 9)
        self.assertFalse(first["items"])
        late.rename(file)
        later = self.advance()
        self.assertTrue(later["items"])
        # A selector gap never shifts the suffixes of subsequent books.
        omitted = self.lots[D, E]
        protocol.write(
            self.base.with_suffix(".omissions.json"),
            dict(capture_id=self.state["capture_id"], missing={str(int(omitted.stem[-3:])): E}),
        )
        partial = self.advance()
        self.assertLess(partial["usable"], 9)
        self.assertTrue(partial["items"])
        for book in partial["items"][0]["books"]:
            self.assertEqual(book["lot_id"], self.lots[tuple(book["pair"])].stem)
            self.assertNotIn(E, book["pair"])

    def test_foreign_ids_or_duplicate_book_cannot_join(self):
        file = self.lots[C, A]
        original = protocol.read(file)
        for key in ("session", "capture_id", "service", "scan_id", "lot_id"):
            with self.subTest(key=key):
                protocol.write(file, dict(original, **{key: "wrong"}))
                self.assertFalse(self.advance()["items"])
                protocol.write(file, original)
                self.assertTrue(self.advance()["items"])
        csv = self.root / "market_data.csv"
        data = csv.read_bytes()
        row = next(r for r in data.splitlines(keepends=True) if file.stem.encode() in r)
        csv.write_bytes(data + row)
        self.assertFalse(self.advance()["items"])
        csv.write_bytes(data)
        self.assertTrue(self.advance()["items"])

    def test_revised_inputs_while_sizing_do_not_escape(self):
        real = engine.discovery

        def slow(*args):
            result = real(*args)
            protocol.write(self.wallet, {D: 0})
            return result

        with patch.object(engine, "discovery", side_effect=slow):
            self.assertIsNone(self.advance())
        self.assertFalse(self.advance()["items"])
        protocol.write(self.wallet, {D: 2})
        self.assertTrue(self.advance()["items"])
        self.gold.return_value = dict(balance=1, session="gold")
        self.assertFalse(self.advance()["items"])
        self.gold.return_value = dict(balance=60000, session="gold")
        with patch.object(
            arb.trade_log,
            "history",
            return_value=[
                {
                    "Status": "Pending",
                    "Prediction": '{"best_loop":{"orders":[{"give":"Divine Orb",'
                    '"take":"Chaos Orb","offered":2,"requested":36}]}}',
                }
            ],
        ):
            self.assertFalse(self.advance()["items"])

    def test_cancel_or_restart_is_not_an_arrival(self):
        for field, val in (
            ("phase", "aborted"),
            ("phase", "finished"),
            ("service", "other"),
            ("session", "other"),
            ("capture_id", "other"),
            ("last_scan_id", 1),
        ):
            protocol.write(self.path, dict(self.state, **{field: val}))
            with self.assertRaises(ValueError):
                self.advance()
        self.assertFalse(self.updates)

    def test_transient_sidecar_lock_retries_without_new_files(self):
        real = protocol.read
        file = self.lots[C, A]

        def denied(path, *args):
            if path == file:
                raise PermissionError("busy")
            return real(path, *args)

        with patch.object(protocol, "read", side_effect=denied):
            self.assertFalse(self.advance()["items"])
        self.assertTrue(self.advance()["items"])

    def test_same_capture_replaced_while_scoring(self):
        real = engine.discovery

        def replace(*args):
            answer = real(*args)
            protocol.write(self.path, dict(self.state, capture_id="replacement"))
            return answer

        with patch.object(engine, "discovery", side_effect=replace):
            with self.assertRaises(ValueError):
                self.advance()
        self.assertFalse(self.updates)

    def test_shelf_after_verified_result_and_rejection_of_mismatched_evidence(self):
        protocol.write(self.path, self.finished)
        self.finish()
        self.capture()
        answer = self.finish()
        state = protocol.read(self.path)
        shelf = worker.shelf(self.root, self.root, state, answer["timestamp"])
        self.assertEqual(shelf["source_scan"], 0)
        self.assertEqual(shelf["result_timestamp"], answer["timestamp"])
        selected = next(x for x in shelf["items"] if x["selected"])
        self.assertEqual(selected["candidate"], answer["plan"]["candidates"][0])
        self.assertEqual(selected["terms"], answer["best_loop"]["orders"])
        with self.assertRaises(ValueError):
            worker.shelf(self.root, self.root, state, "wrong")
        file = planner.path(self.root, SESSION, 1).with_suffix(".coverage.json")
        bad = protocol.read(file)
        bad["markets"][0]["depth"] = "changed"
        protocol.write(file, bad)
        with self.assertRaises(ValueError):
            worker.shelf(self.root, self.root, state, answer["timestamp"])


class Choices(unittest.TestCase):
    """Small artificial inventories and books reproducing the two lost-choice cases."""

    @staticmethod
    def make(route, prep=(), preference="efficiency"):
        legs = [list(pair) for pair in prep] + [list(p) for p in zip(route, route[1:] + route[:1])]
        return dict(route=route, legs=legs, preference=preference, funding=len(prep))

    def compare(self, choices, levels, select=0):
        import pandas as pd
        import discovery_coverage as dc

        # Only shapes and original instructions go in the old record.
        selected = choices[select]
        original = dict(
            session=SESSION,
            scan_id=4,
            timestamp="original",
            plan=dict(mode="discovery", candidates=choices, previews=[[] for _ in choices]),
        )
        ref = dict(session=SESSION, scan_id=4, index=select, timestamp="original")
        req = dict(
            mode="refresh",
            selected=selected,
            policy=planner.POLICY,
            previous=6,
            discovery_ref=ref,
            pairs=list(map(list, levels)),
        )
        result = dict(session=SESSION, scan_id=7, timestamp="current", plan=req)
        proof = dict(
            session=SESSION,
            scan_id=7,
            capture_id="cap",
            service="ocr",
            league="L",
            markets=[],
            status="complete",
            usable=len(levels),
        )
        inputs = dict(
            wallet={D: 5, E: 450, C: 3},
            pending=[],
            held=[],
            request=req,
            fees={D: 800, C: 160, E: 120, A: 500},
            gold=dict(balance=500000),
        )
        rows = []
        for n, ((x, y), (bid, ask)) in enumerate(levels.items()):
            lot = f"scan_000007_{n:03d}"
            stamp = f"2025-01-01 00:00:{n:02d}"
            part = pd.DataFrame(
                [
                    dict(
                        scan_id=7,
                        lot_id=lot,
                        currency_have=x,
                        currency_want=y,
                        timestamp_utc=stamp,
                        trade_type=side,
                        row_num=1,
                        stock=5000,
                        ratio=ratio,
                    )
                    for side, ratio in (("available_trades", bid), ("competing_trades", ask))
                ]
            )
            proof["markets"].append(
                dict(pair=[x, y], lot_id=lot, depth=dc.depth_id(part), status="verified", utc=stamp)
            )
            rows.append(part)
        return original, result, pd.concat(rows), inputs, proof

    def test_shared_exit_13_to_20_and_unobserved_detour(self):
        choices = [
            self.make([D, C, A]),
            self.make([D, C, E, A], preference="profit"),
            self.make([C, A, D], [(D, C)]),
        ]
        args = self.compare(choices, {(D, C): (25, 26), (C, A): (0.625, 1), (D, A): (12, 20)})
        shelf = scan_preview.reassess(*args)
        self.assertEqual([x["status"] for x in shelf["items"]], ["unsupported", "missing", "unsupported"])
        detour = shelf["items"][1]
        self.assertEqual(set(map(tuple, detour["missing"])), {(C, E), (D, E), (E, A)})
        self.assertIsNone(detour["candidate"])
        self.assertFalse(detour["terms"])
        self.assertEqual(detour["exit_utc"], "2025-01-01T00:00:02+00:00")
        self.assertTrue(all(b["lot_id"].startswith("scan_000007_") for b in detour["books"]))
        # Revised reference cannot silently select the wrong candidate.
        args[3]["request"]["discovery_ref"]["index"] = 1
        with self.assertRaises(ValueError):
            scan_preview.reassess(*args)

    def test_recheck_original_even_if_selected_lost_and_top_three_change(self):
        first = self.make([D, C, A])
        other = self.make([D, E, A], preference="profit")
        args = self.compare(
            [first, other],
            {
                (D, C): (25, 26),
                (C, A): (0.625, 1),
                (D, A): (12, 20),
                (D, E): (300, 310),
                (E, A): (0.08, 0.09),
            },
        )
        lost, survivor = scan_preview.reassess(*args)["items"]
        self.assertEqual((lost["selected"], lost["status"]), (True, "unsupported"))
        self.assertEqual((survivor["selected"], survivor["status"]), (False, "supported"))
        self.assertEqual(scan_preview.choice_key(survivor["candidate"]), scan_preview.choice_key(other))
        self.assertEqual(survivor["candidate"]["investment"], 5)
        self.assertEqual(survivor["candidate"]["profit"], 1)
        self.assertEqual(survivor["terms"][-1]["requested"], 6)
        args[2].loc[:, "stock"] = 1
        with self.assertRaises(ValueError):
            scan_preview.reassess(*args)


class Supervisor(unittest.TestCase):
    def test_terminal_priority_and_service_failure(self):
        state = dict(
            phase="capturing", session=SESSION, last_scan_id=12, league="L", capture_id="one", service="s"
        )
        record = dict(session=SESSION, scan_id=12, timestamp="final", plan={"mode": "refresh"})
        self.assertIsNone(scan_preview._context(SESSION, state, record))
        self.assertIsNone(scan_preview._context(SESSION, dict(state, phase="aborted"), record))
        attempted = Event()

        def failed(*args):
            attempted.set()
            raise OSError("Unavailable")

        with patch.object(scan_preview.PreviewService, "_run", failed):
            service = scan_preview.PreviewService(".", ".", SESSION)
            self.addCleanup(service.close)
            self.assertIsNone(service.poll(dict(state, phase="finished"), record))
            self.assertTrue(attempted.wait(2))
            self.assertIsNone(service.poll({}))
            service.close()
            service._thread.join(2)
            self.assertFalse(service._thread.is_alive())

    def test_slow_worker_supersession_duplicate_poll_and_close(self):
        state = dict(
            phase="capturing", session=SESSION, last_scan_id=12, league="L", capture_id="first", service="s"
        )
        entered, release, second, published = Event(), Event(), Event(), Event()

        def blocked(service, epoch, context):
            if context[0]["capture_id"] == "first":
                entered.set()
                release.wait(3)
                service._publish(epoch, {"scan_id": 12})
            else:
                second.set()
                service._publish(epoch, {"scan_id": 13, "items": [1]})
                published.set()

        with patch.object(scan_preview.PreviewService, "_run", blocked):
            service = scan_preview.PreviewService(".", ".", SESSION)
            self.addCleanup(service.close)
            self.assertIsNone(service.poll(state))
            self.assertTrue(entered.wait(2))
            state.update(capture_id="next", last_scan_id=13)
            self.assertIsNone(service.poll(state))
            release.set()
            self.assertTrue(second.wait(2) and published.wait(2))
            a = service.poll(state)
            self.assertEqual(a["scan_id"], 13)
            self.assertEqual(a["generation"], 1)
            a["items"].clear()
            self.assertEqual(service.poll(state)["items"], [1])
            self.assertIsNone(service.poll(dict(state, phase="finished")))
            self.assertIsNone(service.poll(dict(state, session="desk-unknown")))
            service.close()
            service.close()
            self.assertIsNone(service.poll(state))
            service._thread.join(2)
            self.assertFalse(service._thread.is_alive())
