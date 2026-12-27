"""Guarded reader -> official files -> funding and earnings. No live inputs."""
from contextlib import closing
import csv
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

import bag_units
import currency_tab as ct
import inventory_value as iv
import stash_coverage as storage
import wealth

A, V, E, D = "Orb of Alchemy", "Vaal Orb", "Exalted Orb", "Divine Orb"
Q = "Weathered Crisis Fragment"
H = "Greater Essence of the Mind"
L = "Diluted Liquid Ire"
UNREAD = (A, None, "unverified vacancy", None)
BLANK = (None, 0, None, None)


def stack(name, qty):
    return (name, qty, None, 1.0)


class IndependentWallet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reader = ct.Reader()
        cls.frame = np.full((1440, 2560, 3), 28, np.uint8)
        for box, ref in zip(ct.ANCHORS, cls.reader.anchors):
            ct.crop(cls.frame, box)[:] = ref

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.root / "my_currency.json"
        self.initial = {A: 7, V: 9, E: 12, D: 3, H: 14, L: 2, "untracked": 77}
        self.file.write_text(json.dumps(self.initial))
        (self.root / "league.json").write_text('{"league":"Test","start_utc":"2025-01-01T00:00:00Z"}')
        self.db = self.root / "observations.sqlite3"
        self.db.touch()
        self.sync = ct.BalanceSync(self.root)
        self.items = {ct.FIXED[k]: stack(k, self.initial[k]) for k in (A, V, E, D)}

    def read(self):
        # Only cell decisions are synthetic. Exercise the actual full-frame
        # layout checks, alias handling, aggregation and persistence.
        def slot(tile, pos, fixed, *, bag):
            return self.items.get(pos, BLANK)
        with patch.object(self.reader, "read_slot", new=slot):
            return self.reader.from_image(self.frame)

    def check(self):
        r = self.read()
        self.assertFalse(self.sync.observe(r))
        self.assertFalse(self.sync.observe(r))
        return self.sync.observe(r)

    def saved(self):
        return json.loads(self.file.read_bytes())

    def funding(self):
        return storage.funding_counts(self.saved(), storage.latest(self.root))

    def rows(self):
        with wealth.ledger(self.root).open(encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    def test_alchemy_010_with_transfer_and_return_to_clear(self):
        self.check()
        last = self.sync.last_read
        self.items.update({ct.FIXED[A]: UNREAD, ct.FIXED[V]: stack(V, 7),
                           ct.BAG[47]: stack(A, 15), ct.BAG[11]: (Q, None, bag_units.SHARED, .97)})
        self.assertTrue(self.check())
        self.assertEqual(self.saved(), {**self.initial, V: 7})
        self.assertEqual(self.funding()[V], 7)
        self.assertNotIn(A, self.funding())
        a = wealth.last_read(self.root)
        self.assertEqual(a["before"][V], 9)
        self.assertEqual(a["visible"]["bag"][A], 15)
        self.assertNotIn(A, a["stash"])
        self.assertNotIn(Q, a["stash"])
        self.assertEqual(a["coverage"]["unresolved"][A], last)
        self.assertIsNone(iv.paired(a, self.saved()))
        self.assertTrue(self.sync.pending)
        self.assertIsNone(self.sync.checked)
        for _ in range(8):
            self.assertFalse(self.sync.observe(self.read()))
        self.assertEqual(len(self.rows()), 1)
        self.sync = ct.BalanceSync(self.root)
        self.assertEqual(self.sync.last_read, last)
        self.assertTrue(self.sync.pending)
        self.items.pop(ct.BAG[47])
        self.items[ct.FIXED[A]] = stack(A, 10)
        self.assertTrue(self.check())
        self.assertEqual(self.saved(), {**self.initial, V: 7, A: 10})
        self.assertEqual(self.funding()[A], 10)
        self.assertNotEqual(last, self.sync.last_read)
        self.assertFalse(self.sync.pending)
        self.assertNotIn(A, self.sync.coverage.get("unresolved", {}))

    def test_split_transfer_acquire_spend_and_same_amount_recovery(self):
        self.items[ct.FIXED[A]] = UNREAD
        self.items[ct.FIXED[V]] = BLANK
        self.items[ct.BAG[1]] = stack(V, 4)
        self.items[ct.BAG[2]] = stack(V, 5)
        self.assertFalse(self.check())
        self.assertEqual(self.saved(), self.initial)
        self.assertNotIn(A, self.funding())
        self.assertIsNone(storage.latest_check(self.db))
        self.assertEqual(wealth.last_read(self.root)["bag"][V], 9)
        self.items.update({ct.FIXED[V]: stack(V, 4), ct.BAG[1]: BLANK, ct.BAG[2]: stack(V, 5)})
        self.assertFalse(self.check())
        self.assertEqual(self.saved(), self.initial)
        self.items.update({ct.BAG[1]: stack(V, 1), ct.FIXED[D]: BLANK, ct.FIXED[E]: stack(E, 55)})
        self.assertTrue(self.check())
        final = {**self.initial, D: 0, V: 10, E: 55}
        self.assertEqual(self.saved(), final)
        self.assertEqual((self.funding()[V], self.funding()[E]), (10, 55))
        self.items[ct.FIXED[A]] = stack(A, 7)
        self.assertFalse(self.check())
        self.sync = ct.BalanceSync(self.root)
        self.assertFalse(self.sync.pending)
        self.assertEqual(self.funding()[A], 7)
        self.assertEqual(self.saved(), final)
        self.assertIsNotNone(self.sync.last_read)

    def test_new_unknown_tier_keeps_whole_family_and_frees_unrelated_balances(self):
        # Strong icon competition without an intact badge. A family
        # result is an exclusion only, never a choice of tier.
        pos = ct.BAG[7]
        self.items[pos] = (None, 2, "icon", .97)
        self.items[ct.FIXED[V]] = stack(V, 3)
        self.items[ct.FIXED[E]] = stack(E, 25)
        with patch.dict(self.reader._matches, {pos: (b"stamp", (None, .97), (E, .97, .71))}):
            self.assertTrue(self.check())
        self.assertEqual(self.saved(), {**self.initial, V: 3})
        self.assertEqual(set(self.sync.audit["blocked"]), {E, "Greater " + E, "Perfect " + E})
        self.assertNotIn(E, self.funding())
        self.assertEqual(self.funding()[D], 3)

    def test_genuine_unknown_then_identified_count_failure_and_gear(self):
        self.items.update({ct.BAG[58]: (None, None, "icon", .881), ct.BAG[0]: stack(E, 5),
                           ct.BAG[11]: (None, None, None, .49), ct.FIXED[D]: stack(D, 4)})
        self.assertFalse(self.check())
        self.assertEqual(self.saved(), self.initial)
        self.assertFalse(self.sync.audit["stash"])
        self.assertEqual(self.sync.audit["visible"]["bag"], {E: 5})
        self.assertNotIn(E, self.funding())
        self.items[ct.BAG[58]] = (E, None, "digits", .96)
        self.items[ct.FLEX[0]] = (V, None, "digits", .98)
        self.items[ct.FIXED[A]] = UNREAD
        self.assertTrue(self.check())
        self.assertEqual(self.saved(), {**self.initial, D: 4})
        self.assertTrue({E, V, A}.isdisjoint(self.funding()))
        self.assertEqual(self.funding()[D], 4)
        self.items[ct.BAG[58]] = stack(E, 1)
        self.assertTrue(self.check())
        self.assertEqual(self.saved(), {**self.initial, D: 4, E: 18})
        self.assertEqual(self.funding()[E], 18)

    def test_cursor_interruption_obstruction_missing_scope_and_changed_stack(self):
        self.items.update({ct.FIXED[A]: UNREAD, ct.FIXED[E]: stack(E, 9)})
        r = self.read()
        for view in (r, r, None, r, r):
            self.assertFalse(self.sync.observe(view))
        self.assertEqual(self.saved(), self.initial)
        self.items[ct.FIXED[E]] = stack(E, 7)
        self.assertFalse(self.sync.observe(self.read()))
        self.items[ct.BAG[1]] = (None, None, "obscured", None)
        for bad in (self.read(), replace(r, paired=False), replace(r, stash={**r.stash, E: 90}),
                    replace(r, warnings=("layout failed",)), replace(r, scope=None)):
            self.sync.observe(None)
            for _ in range(4):
                self.assertFalse(self.sync.observe(bad))
        self.assertEqual(self.saved(), self.initial)
        self.assertFalse(wealth.ledger(self.root).exists())

    def test_unseen_storage_and_user_managed_holdings(self):
        self.sync.coverage = dict(portable=[L, E], views={"essence": dict(stacks={L: 2, E: 12})})
        self.sync.prior_manual = {D}
        self.items.update({ct.FIXED[A]: UNREAD, ct.FIXED[V]: stack(V, 7),
                           ct.BAG[0]: stack(D, 3), ct.BAG[1]: stack(E, 2),
                           ct.BAG[2]: stack(H, 10), ct.BAG[3]: stack(L, 2)})
        self.assertTrue(self.check())
        self.assertEqual(self.saved(), {**self.initial, V: 7})
        self.assertEqual(self.sync.coverage["views"]["essence"]["stacks"][E], 12)
        self.assertTrue({E, D, H, A}.isdisjoint(self.funding()))
        self.assertTrue({E, D, H, L}.isdisjoint(self.sync.audit["stash"]))
        self.assertNotIn("opening", self.sync.audit)
        # A visit to a different tab does not rehabilitate Alchemy.
        other = ct.Reading({H: 14}, {H: 0}, (), panel="essence")
        for _ in range(3):
            self.sync.observe(other)
        self.assertNotIn(A, self.funding())
        self.assertIn(A, self.sync.coverage["unresolved"])

    def test_manual_review_rebased_and_manual_edit_not_overwritten(self):
        self.items.update({ct.FIXED[A]: (A, None, "digits", .98), ct.FIXED[E]: stack(E, 5)})
        self.assertTrue(self.check())
        audit = self.sync.audit
        self.assertEqual(audit["before"], self.saved())
        entries = ct.wallet_review.fields(self.saved(), audit)
        entries[A] = 17
        self.assertTrue(self.sync.save_partial_review(self.saved(), audit, entries))
        self.assertNotIn(A, self.funding())
        self.assertEqual([x["Event"] for x in self.rows()], ["Inventory", "Edit"])
        self.sync = ct.BalanceSync(self.root)
        self.items[ct.FIXED[A]] = stack(A, 19)
        self.items[ct.FIXED[V]] = (V, None, "digits", .97)
        self.items[ct.FIXED[D]] = stack(D, 1)
        self.assertTrue(self.check())
        self.assertEqual(self.saved(), {**self.initial, E: 5, A: 17, D: 1})
        self.assertNotIn(A, self.funding())
        other = {**self.saved(), E: 70}
        wealth.save_balances(self.root, self.saved(), other)
        self.sync = ct.BalanceSync(self.root)
        self.items[ct.FIXED[D]] = stack(D, 2)
        self.assertTrue(self.check())
        self.assertEqual(self.saved(), {**other, D: 2})
        self.assertNotIn(E, self.funding())

    def test_session_and_downstream_accounting(self):
        # E and A picked up before a partial check. The unreadable A must
        # survive until its later full confirmation with no second gain.
        self.items.update({ct.FIXED[A]: UNREAD, ct.FIXED[E]: stack(E, 14)})
        # Capture and simulated ledger rows share the same clock.
        with patch.object(ct, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = [datetime.fromtimestamp(t, timezone.utc) for t in (5, 10)]
            self.check()
            partial = wealth.last_read(self.root)
            wallet = self.saved()
            self.items[ct.FIXED[A]] = stack(A, 10)
            self.check()
            full = wealth.last_read(self.root)
        receipts = [(0, self.initial, {}), (5, wallet, partial), (10, self.saved(), full)]
        def frame(t, values, login=False):
            return dict(a=t, b=t+1, focus="foreground", scene="field", code="field",
                        panel=None, wallet="visible", login=login,
                        bag=json.dumps(dict(counts=values, stash=False)))
        states = [frame(1, {}), frame(2, {E: 2, A: 3}), frame(6, {V: 9})]
        with closing(sqlite3.connect(":memory:")) as db:
            between = {}
            moves = iv.for_session(db, receipts, states, 1, 12, True, between=between)
            self.assertEqual([(m["item"], m["delta"], m["confirmed"]) for m in moves],
                             [(E, 2, 5), (A, 3, 10)])
            self.assertEqual(len(iv.performance(receipts, moves, between)), 2)
            # Across sessions the first confirmation for each currency is
            # opening capital, unless supported by earlier bag evidence.
            between = {}
            moves = iv.for_session(db, receipts, [], 1, 12, True, between=between)
            self.assertEqual(between, {5: {E: 2}, 10: {A: 3}})
            self.assertFalse(iv.performance(receipts, moves, between))
            states[1]["login"] = True
            self.assertFalse(iv.for_session(db, receipts, states, 1, 12, True))

    def test_only_real_movements_display_and_all_receipts_round_trip(self):
        import archive_export
        import session_review

        self.items[ct.FIXED[A]] = UNREAD
        self.assertFalse(self.check())
        self.items[ct.FIXED[E]] = stack(E, 11)
        self.assertTrue(self.check())
        self.sync.observe(None)
        self.assertFalse(self.check())
        self.items[ct.FIXED[A]] = stack(A, 9)
        self.assertTrue(self.check())
        self.assertEqual(len(list(archive_export.wallet_records(self.root, "Test"))), 4)
        self.assertEqual(len(wealth.recent(self.root)[0]), 2)
        receipts = []
        markers = session_review.currency(self.root, 0, 9999999999, [], [], [], receipts=receipts)
        self.assertEqual(len(receipts), 4)
        self.assertEqual(len(markers), 2)
        self.assertNotIn("lower", markers[-1])

    def test_latest_partial_time_is_preserved_when_a_different_field_fails(self):
        self.items[ct.FIXED[A]] = UNREAD
        self.check()
        checked = self.sync.audit["at"]
        self.items[ct.FIXED[A]] = stack(A, 9)
        self.items[ct.FIXED[E]] = (E, None, "digits", .98)
        self.assertTrue(self.check())
        self.assertEqual(self.sync.coverage["unresolved"][E], checked)
        self.assertNotIn(A, self.sync.coverage["unresolved"])
        self.assertIsNone(self.sync.coverage["unresolved"][H])
        self.assertIsNone(self.sync.last_read)
        self.assertEqual(self.funding()[A], 9)
        self.assertNotIn(E, self.funding())

    def test_standalone_clear_without_recorder_does_not_leave_an_old_funding_hold(self):
        self.db.unlink()  # empty, disposable test profile
        self.items[ct.FIXED[A]] = UNREAD
        self.assertFalse(self.check())
        self.assertNotIn(A, self.funding())
        self.items[ct.FIXED[A]] = stack(A, 7)
        self.assertFalse(self.check())
        self.sync = ct.BalanceSync(self.root)
        self.assertFalse(self.sync.pending)
        self.assertEqual(self.funding()[A], 7)
        self.assertIsNotNone(self.sync.last_read)
        self.assertFalse(self.db.exists())

    def test_external_change_and_failure_are_atomic(self):
        self.items.update({ct.FIXED[A]: UNREAD, ct.FIXED[V]: stack(V, 1)})
        self.file.write_text(json.dumps({**self.initial, D: 5}))
        self.assertTrue(self.check())
        self.assertEqual(self.saved()[D], 5)
        self.items[ct.FIXED[V]] = stack(V, 3)
        with patch.object(wealth, "record", side_effect=OSError("offline")), self.assertRaises(OSError):
            self.check()
        self.assertEqual(self.saved()[V], 1)
        self.assertEqual(self.funding()[V], 1)
