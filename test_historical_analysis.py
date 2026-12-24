"""Synthetic replay only, with no live profile or game dependency."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import archive_export
import campaign_gold
import gameplay_log
from gold_sessions import Session, iso
import historical_analysis as h
import session_review


def change(n, t=10, **kw):
    return dict(
        dict(
            seq=t,
            a=t - 1,
            b=t,
            label="unknown",
            balance=100 + n,
            net=n,
            code="MapDune",
            place="Dune",
            kind="map",
            away=False,
            mixed=False,
            panels=[],
            trade=None,
            movement=[],
        ),
        **kw,
    )


def entry(t, seed):
    return dict(t=t, kind="entry", area="MapDune", level=73, seed=seed)


class CaptureTests(unittest.TestCase):
    def test_precise_events_privacy_and_delivery(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(
            "os.environ", {"POM_CHARACTER": "Runner", "POM_PLAYTHROUGH": "second"}
        ):
            root = Path(temp)
            log = root / "Client.txt"

            def line(s, tick):
                return f"2026/12/19 12:34:56 {tick} abc {s}\r\n".encode()

            gen = '[DEBUG Client 5] Generating level 73 area "MapDune" with seed 999'
            level = "[INFO Client 5] : Runner (Class) is now level 45"
            log.write_bytes(
                b"".join(
                    line(s, i)
                    for i, s in enumerate(
                        [
                            gen,
                            gen,
                            level,
                            "[INFO Client 5] : Runner has been slain.",
                            level.replace("Runner", "Other"),
                            level.replace("Client 5", "Client 7"),
                            "[INFO Client 5] #Someone: " + gen,
                            "[INFO Client 5] #Someone: " + level,
                        ]
                    )
                )
            )
            ctx = campaign_gold.Context(log)
            ctx.pid = 5
            ctx.poll()
            trace = ctx.trace(True, (2560, 1440))
            self.assertEqual(trace["playthrough"], "second")
            self.assertEqual([e["kind"] for e in trace["events"]], ["entry", "entry", "level", "death"])
            self.assertNotIn("Someone", json.dumps(trace))
            self.assertNotIn("events", ctx.trace(True))
            self.assertEqual(ctx.seed, "999")
            t = h.timestamp(trace["events"][0]["utc"])
            self.assertEqual(len(list(gameplay_log.recover(log, t, t + 1, "Runner"))), 5)
            self.assertFalse(list(gameplay_log.recover(log, t - 5, t, "Runner")))
            db = sqlite3.connect(root / "observations.sqlite3")
            try:
                campaign_gold.initialize(db)
                session = Session(db, t)
                session.update(t, "foreground", "hidden", ctx, trace=trace)
                session.update(t + 1, "foreground", "hidden", ctx, trace=ctx.trace(True))
                session.finish()
                projection = session_review.review(db, root)["history"]
                self.assertEqual(len(projection["log"]), 4)
                self.assertEqual(len(projection["instances"][0]["entries"]), 2)
                self.assertEqual(projection["passes"], ["second"])
                packets = [
                    json.loads(r[-1]) for r in archive_export.records(root, "test") if r[1] == "state"
                ]
                self.assertEqual(sum(len(r["trace"].get("events", [])) for r in packets), 4)
            finally:
                db.close()
            ctx.consume(line("[INFO Client 5] Connected to atl.login.pathofexile2.com", 9).strip())
            self.assertIsNone(ctx.seed)
            self.assertEqual(ctx.trace(True)["events"][0]["kind"], "login")

    def test_instance_boundaries_and_minimum_time(self):
        states = [dict(a=0, b=240, code="MapDune", focus="foreground", panel=None)]
        log = [entry(1, "a"), entry(41, "b"), entry(71, "a"), dict(t=91, kind="login")]
        changes = [
            change(10),
            change(80, 42, a=39),
            change(1, 45),
            change(20, 80),
            change(5, 84, away=True),
            change(7, 87, mixed=True),
            change(44, 95),
        ]
        lines = h.statement(changes, {}, states, [])["lines"]
        a, b = h.instances(log, states, changes, 0, 240, lines)
        self.assertEqual(
            (a["entries"], a["focus"], a["samples"], a["rate"]), ([1, 71], 60, [10, 80], 1800)
        )
        self.assertEqual((b["net"], b["focus"], b["rate"]), (1, 30, None))


class CashTests(unittest.TestCase):
    def test_buyback_batch_needs_unique_amount_and_active_tab(self):
        def vendor(n, t, panel="vendor"):
            return change(n, t, kind="town", code="G4_town", panels=[panel])

        sales = [vendor(40, 1), vendor(60, 2), vendor(7, 3)]
        undo = vendor(-100, 5, "buyback")
        resale = vendor(100, 6)
        cash = h.statement(sales + [undo, resale], {}, [], [])
        self.assertEqual((cash["receipts"], cash["costs"], cash["net"]), (107, 0, 107))
        self.assertEqual(cash["lines"][3]["links"], [1, 2])
        uncertain = h.statement(sales + [vendor(-100, 5)], {}, [], [])
        self.assertEqual(uncertain["totals"]["Other gains"], 100)
        self.assertEqual(uncertain["totals"]["Unassigned costs"], -100)
        self.assertNotIn("Buybacks", uncertain["totals"])
        for other in [vendor(100, 4), vendor(17, 4, "purchase"), dict(vendor(2, 4), away=True)]:
            self.assertNotIn("Buybacks", h.statement(sales + [other, undo], {}, [], [])["totals"])
        self.assertEqual(h.buyback_matches(sales + [vendor(-100, 50, "buyback")], {}), {})

    def test_map_both_endpoints_and_steps_required(self):
        c = change(
            -40, panels=["stash", "map"], mixed=True, away=True, movement=[[5, 100, 90], [6, 90, 60]]
        )
        self.assertEqual(h.infer(c)[0], "Campaign map")
        for steps in ([[5, 110, 70]], [[5, 100, 90], [6, 85, 60]], [[5, 100, 110], [6, 110, 60]]):
            self.assertEqual(h.infer(dict(c, movement=steps))[0], "Unassigned costs")
        self.assertEqual(h.infer(change(-10, kind="town", panels=["purchase"]))[0], "Unassigned costs")
        self.assertEqual(h.infer(change(-10, kind="town", panels=["buyback"]))[0], "Unassigned costs")

    def test_spend_buckets_are_independent_from_time_and_choice(self):
        cs = [change(25), change(-40, 12), change(4, 14), change(-3, 16)]
        notes = {
            10: dict(basis="split", parts={"Vendor receipts": 35, "Campaign map": -10}),
            12: dict(
                basis="checked", parts={"Loop fees": -40}, campaign_choice={"Loop fees": "Optional"}
            ),
            14: dict(
                basis="checked",
                parts={"Exchange returns": 4},
                campaign_choice={"Exchange returns": "Optional"},
            ),
        }
        s = h.statement(cs, notes, [], [{"a": 9, "b": 9.5}])
        self.assertEqual((s["net"], s["receipts"], s["costs"], s["optional"]), (-14, 35, 49, 36))
        self.assertEqual(s["timed"], [35, 0])
        self.assertEqual(len(s["lines"]), 5)
        self.assertEqual(s["lines"][-1]["campaign"], "Unknown")
        self.assertEqual(
            h.statement(cs, notes, [dict(a=8, b=10, focus="unobserved")], [])["timed"], [0, 0]
        )

    def test_reviewed_costs_and_mixed_exchange_replace_only_the_matched_lines(self):
        changes = [change(-12, 1), change(-7, 2), change(-5, 3, mixed=True)]
        parts = [{"Recruitment": -12}, {"Merchant fees": -7},
                 {"Vendor receipts": 9, "Pickup sample": 3, "Loop fees": -17}]
        rows = [dict(seq=c["seq"], id=str(c["seq"]), previous_utc=iso(c["a"]),
                     observed_utc=iso(c["b"]), balance=c["balance"], net=c["net"])
                for c in changes]
        notes = [dict(r, session_id="s", event_id=r["id"], wallet_net=r["net"],
                      basis="Reviewed sequence", parts=p) for r, p in zip(rows, parts)]
        notes[-1]["balance_path"] = [100, 109, 112, 95]
        annotations = h.checked_annotations(dict(session_id="s", annotations=notes), rows)
        raw = h.statement(changes, {}, [], [])
        reviewed = h.statement(changes, annotations, [], [])
        self.assertEqual(raw["totals"], {"Unassigned costs": -24})
        self.assertEqual(reviewed["net"], raw["net"])
        self.assertEqual((reviewed["receipts"], reviewed["costs"]), (12, 36))
        self.assertNotIn("Unassigned costs", reviewed["totals"])

    def test_stale_duplicate_imbalanced_or_orphaned_annotations(self):
        rows, notes = [], []
        for i, n in enumerate([55, 35, -90]):
            r = dict(seq=i, id=str(i), previous_utc=iso(i), observed_utc=iso(i + 1), net=n, balance=500)
            rows.append(r)
            notes.append(
                dict(
                    r,
                    session_id="s",
                    basis="Matched batch",
                    event_id=str(i),
                    wallet_net=n,
                    parts={"Reversed sales" if n > 0 else "Buybacks": n},
                    link_seq=[2] if n > 0 else [0, 1],
                )
            )

        def check(anns):
            return h.checked_annotations(dict(session_id="s", annotations=anns), rows)

        self.assertEqual(len(check(notes)), 3)
        for bad in [
            notes + notes,
            notes[:2],
            [dict(notes[0], event_id="wrong")] + notes[1:],
            [dict(notes[0], parts={"Reversed sales": 59})] + notes[1:],
            [dict(notes[0], parts={"Reversed sales": 54, "Other gains": 1})] + notes[1:],
        ]:
            with self.assertRaises((ValueError, KeyError)):
                check(bad)

    def test_note_never_changes_original_clock(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.history.json"
            session = dict(id="s", start=0, seen=20)
            states = [
                dict(a=0, b=16, kind="town", focus="foreground", panel=None),
                dict(a=16, b=20, kind="town", focus="background", panel=None),
            ]
            note = dict(a=10, b=20, exclude=True, label="Likely break")
            for notes in [[], [note], [note, note]]:
                p.write_text(json.dumps(dict(session_id="s", context=notes)), encoding="utf8")
                if len(notes) > 1:
                    with self.assertRaises(ValueError):
                        h.project(p, session, [], states, [], [])
                else:
                    r = h.project(p, session, [], states, [], [])
                    self.assertEqual(r["focus"], [16, 10 if notes else 16])
                    self.assertIsNone(r["cash"])
