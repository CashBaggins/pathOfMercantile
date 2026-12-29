import json
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from currency_status import CurrencyFeed
import inventory_value as iv
import session_review
import wealth


E = wealth.EX


def state(a, n=None, *, stash=False, panel=None, area="Map A", focus="foreground"):
    return dict(
        a=a,
        b=a + 1,
        code=area,
        scene=area,
        focus=focus,
        panel=panel,
        wallet="visible",
        bag=None
        if n is None
        else json.dumps({"stash": stash, "counts": {E: n} if n else {}}),
    )


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class Projections(unittest.TestCase):
    def test_multi_item_deposit_retains_latest_sighting_across_groups(self):
        c = wealth._Changes(
            ("s", 100, None), datetime.fromtimestamp(4000, timezone.utc)
        )
        c.observe(dict(Event="Reference", Timestamp=stamp(50), **{E: 10}))
        wallet = {E: 12, "Other": 1}
        c.observe(dict(Event="Inventory", Timestamp=stamp(300), **wallet))
        moves = [
            dict(t=t, item=name, delta=1, confirmed=300)
            for t, name in [(200, E), (240, E), (210, "Other")]
        ]
        result = c.totals(wallet, {E: 0.01, "Other": 0.03}, moves)
        self.assertAlmostEqual(result["ChangeEx"], 1)
        self.assertEqual(result["ChangedAt"], 240)

    def run_bag(self, states, *, events=(), live=True):
        return list(iv.replay(states, {E: 10}, events, live=live))

    def test_repeated_bag_and_transfer(self):
        states = [
            state(1, 2),
            state(2, 4),
            state(3, 4),
            state(4, 0, stash=True),
            state(5, 0),
        ]
        pending = self.run_bag(states)
        self.assertEqual(
            [(m["t"], m["delta"], m["scene"]) for m in pending], [(2, 2, "Map A")]
        )
        self.assertEqual(iv.adjusted({E: 10}, pending), {E: 12})
        confirmed = self.run_bag(states, events=[(4.5, {E: 12}, {})])
        self.assertEqual(confirmed, [dict(pending[0], confirmed=4.5)])
        self.assertEqual(iv.adjusted({E: 12}, confirmed), {E: 12})
        self.assertEqual(self.run_bag(states, live=False), [])

    def test_login_rebases_and_fresh_instance_blocks_credit(self):
        login = iv.add_context(state(3, 20), '{"events":[{"kind":"login"}]}')
        states = [state(1, 0), state(2, 5), login, state(4, 21)]
        self.assertEqual([m["delta"] for m in self.run_bag(states)], [1])
        self.assertEqual([m["delta"] for m in session_review.bag_movements(states)], [5, None, 1])
        entry = iv.add_context(state(2, 1), '{"events":[{"kind":"entry"}]}')
        self.assertIsNone(self.run_bag([state(1, 0), entry])[0]["area"])

    def test_withdrawal_gap_and_vendor_rebase(self):
        for barrier in (
            state(2, 6, stash=True),
            state(2, panel="stash"),
            state(2, panel="exchange"),
            state(2, panel="vendor"),
            state(2, focus="unobserved"),
        ):
            moves = self.run_bag([state(1, 0), barrier, state(3, 6), state(4, 7)])
            self.assertEqual([(m["t"], m["delta"]) for m in moves], [(4, 1)])
        self.assertEqual(self.run_bag([state(1, 0), state(3, 6)]), [])
        self.assertEqual(
            self.run_bag([state(1, 3), state(2, 0, stash=True), state(3, 0)]), []
        )

    def test_baselines_unpriced_and_mixed_areas(self):
        states = [
            state(1, 7),
            state(2, 8, area="Map B"),
            state(3, 8, area="Map B"),
            state(4, 7, area="Map B"),
        ]
        moves = self.run_bag(states)
        self.assertEqual(moves, [])  # An uncorroborated round trip has no booked flow.
        raw = list(session_review.bag_movements(states))
        self.assertEqual([(m["delta"], m["scene"]) for m in raw[1:]], [(1, "Map B"), (-1, "Map B")])
        self.assertEqual(iv.adjusted({E: 10}, moves), {E: 10})
        self.assertFalse(self.run_bag([state(1, 20), state(2, 1)]))
        self.assertFalse(
            self.run_bag([state(1, 5), state(2, 6)], events=[(1.5, {E: 5}, None)])
        )
        self.assertFalse(iv.paired(dict(bag={E: 1}, stash={E: 2}), {E: 5}))
        with self.assertRaises(ValueError):
            self.run_bag([state(1, 0), state(2, -1)])

    def test_supported_remainder_and_ambiguous_reversals(self):
        states = [state(1, 0), state(2, 1), state(3, 3)]
        self.assertEqual(len(self.run_bag(states, events=[(5, {E: 14}, {})])), 2)
        for total in (10, 11, 9):
            self.assertEqual(self.run_bag(states, events=[(5, {E: total}, {})]), [])
        self.assertEqual(
            self.run_bag(states + [state(4, 2)], events=[(5, {E: 13}, {})]), []
        )
        mixed = states + [state(4, 2)]
        self.assertEqual([m["delta"] for m in session_review.bag_movements(mixed)], [1, 2, -1])
        net, = self.run_bag(mixed, events=[(5, {E: 12}, {})])
        self.assertEqual((net["delta"], net["t"], net["area"], net["net_only"]), (2, 5, None, True))

    def test_window_cutoff_and_review_are_identical_before_and_after_sync(self):
        c = wealth._Changes(
            ("s", 100, None), datetime.fromtimestamp(4000, timezone.utc)
        )
        c.observe(dict(Event="Reference", Timestamp=stamp(50), **{E: 10}))
        states = [state(2198, 0), state(2199, 2), state(2200, 3)]
        with sqlite3.connect(":memory:") as db:
            # Establish unchanged holdings before the pickups. Only then is
            # the extra unit at 3500 known to belong to this session.
            db.execute("CREATE TABLE currency_checks(first_utc,bag)")
            db.execute("INSERT INTO currency_checks VALUES (?, '{}')", (stamp(150),))
            for synced in (False, True):
                wallet = {E: 14 if synced else 10}
                if synced:
                    audit = dict(at=stamp(3500), bag={}, stash=wallet, warnings=[])
                    c.observe(
                        dict(
                            Event="Inventory",
                            Timestamp=stamp(3500),
                            BalanceRead=json.dumps(audit),
                            **wallet,
                        )
                    )
                moves = iv.for_session(db, c.receipts, states, 100, 4000, True)
                mark = c.totals(wallet, {E: 0.005}, moves)
                self.assertAlmostEqual(mark["SessionEx"], 4 if synced else 3)
                self.assertAlmostEqual(mark["PeriodEx"]["30 min"], 2 if synced else 1)
                self.assertAlmostEqual(mark["PeriodEx"]["1 hour"], 4 if synced else 3)
                rows = session_review.earning_times(
                    db, c.receipts, states, 100, 4000, True, {E: 0.005}
                )
                self.assertEqual(
                    [r["t"] for r in rows],
                    [2199, 2200, 3500] if synced else [2199, 2200],
                )
                self.assertAlmostEqual(
                    sum(r["div"] for r in rows), 0.020 if synced else 0.015
                )
                if synced:
                    self.assertIsNone(rows[-1]["area"])
                    self.assertEqual(rows[-1]["delta"], 1)

    def test_real_report_is_read_only_and_unchanged_check_retracts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "league.json").write_text("{}")
            path = root / "my_currency.json"
            path.write_text(json.dumps({E: 10}))
            now = datetime.now().timestamp()
            wealth.record(
                root,
                {E: 10},
                "Reference",
                when=datetime.fromtimestamp(now - 80, timezone.utc),
            )
            ledger = wealth.ledger(root).read_bytes()
            db = sqlite3.connect(root / "observations.sqlite3")
            try:
                db.executescript(
                    """
                    CREATE TABLE wallet(balance,observed_utc);
                    CREATE TABLE gold_sessions(id,start,seen,ended);
                    CREATE TABLE gold_states(session,start,stop,focus,wallet_state,area,scene,panel,bag);
                    CREATE TABLE currency_checks(first_utc,confirmed_utc,bag);
                """
                )
                db.execute(
                    "INSERT INTO gold_sessions VALUES ('s',?,?,NULL)", (now - 60, now)
                )
                db.execute(
                    "INSERT INTO currency_checks VALUES (?,?,?)",
                    (stamp(now - 50), stamp(now - 49), "{}"),
                )
                db.execute(
                    """INSERT INTO gold_states VALUES ('s',?,?,'foreground','visible','a','A',NULL,?)""",
                    (now - 40, now - 20, state(1, 2)["bag"]),
                )
                db.commit()
                view = wealth.report(root)
                self.assertEqual(view.wallet, {E: 10})
                self.assertEqual(view.mark["Projected"], {E: 12})
                self.assertIsNone(view.mark["SessionEx"])
                feed = CurrencyFeed("test", buffer=bytearray(CurrencyFeed.SIZE))
                feed.publish(view, "Watching", stamp(now - 50))
                self.assertTrue(feed.read()["estimated"])
                self.assertAlmostEqual(feed.read()["last_read"], now - 50)
                db.execute(
                    "INSERT INTO currency_checks VALUES (?,?,?)",
                    (stamp(now - 10), stamp(now - 9), "{}"),
                )
                db.commit()
                self.assertFalse(wealth.report(root).mark.get("BagEstimate"))
                self.assertEqual(json.loads(path.read_text()), {E: 10})
                self.assertEqual(wealth.ledger(root).read_bytes(), ledger)
            finally:
                db.close()

    def test_completed_deposit_keeps_original_change_and_manual_edits_clear_it(self):
        c = wealth._Changes(
            ("s", 100, None), datetime.fromtimestamp(4000, timezone.utc)
        )
        c.observe(dict(Event="Reference", Timestamp=stamp(50), **{E: 10}))
        moves = self.run_bag(
            [state(201, 2, stash=True, panel="stash"), state(202, 3), state(203, 5)],
            events=[(201, None, {E: 2}), (300, {E: 13}, {})],
        )
        c.observe(dict(Event="Inventory", Timestamp=stamp(300), **{E: 13}))
        result = c.totals({E: 13}, {E: 0.01}, moves)
        self.assertAlmostEqual(result["ChangeEx"], 2)
        self.assertEqual(result["ChangedAt"], 203)
        c.observe(dict(Event="Edit", Timestamp=stamp(350), **{E: 9}))
        result = c.totals({E: 9}, {E: 0.01}, moves)
        self.assertAlmostEqual(result["ChangeEx"], -4)
        self.assertEqual(result["ChangedAt"], 350)
