"""Synthetic receipt mutations. No capture, real session, or financial writes."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
import unittest

import inventory_value as iv


X, A, C = "Exalted Orb", "Orb of Annulment", "Chaos Orb"
NOW = "1970-01-01T00:00:01+00:00"  # anchor() writes at epoch second 1.
WALLET = {X: 11, C: 7}


def partial():
    return dict(source="currency_partial", at=NOW, unidentified=False,
                coverage=dict(panel="currency_partial", partial_at=NOW,
                              confirmed=[X, A], unresolved={C: None}, deferred=[C]),
                warnings=["Unrelated count"], blocked=[C],
                bag={X: 2, A: 0}, stash={X: 9, A: 0})


def anchor(audit):
    with closing(sqlite3.connect(":memory:")) as db:
        return iv.anchors(db, [(1, WALLET, audit)], 0, 2, [])[1][0]


class ReceiptEvidence(unittest.TestCase):
    def test_scope_sums_only_verified_surfaces(self):
        audit = partial()
        original = deepcopy(audit)
        proof = iv.receipt_evidence(audit, WALLET)
        self.assertEqual(proof["observed"], {X, A})
        self.assertEqual(proof["splits"], {X: (2, 9), A: (0, 0)})
        self.assertEqual(proof["blocked"], {C})
        _, _, bag, scope = anchor(audit)
        self.assertIsNone(bag)
        self.assertEqual(scope["scoped_bag"], {X: 2})
        self.assertEqual(iv.covered({X, A, C, "Other"}, scope), {X, A})
        self.assertEqual(audit, original)

    def test_missing_warning_does_not_promote_partial_or_rebase_inventory(self):
        for warnings in ([], None):
            audit = partial()
            if warnings is None:
                del audit["warnings"]
            else:
                audit["warnings"] = warnings
            self.assertIsNone(iv.paired(audit, WALLET))
            self.assertIsNone(anchor(audit)[2])

    def test_one_invalid_name_keeps_sibling_and_blocks_comparison(self):
        for failure in ("missing", "sum", "negative", "bool", "float", "list", "held", "manual",
                        "blocked", "overlap", "corrections", "deferred", "unresolved",
                        "ownership_conflicts", "portable", "bag_aliases"):
            with self.subTest(failure=failure):
                a = partial()
                if failure == "missing":
                    del a["bag"][X]
                elif failure == "sum":
                    a["stash"][X] += 1
                elif failure in ("negative", "bool", "float", "list"):
                    a["bag"][X], a["stash"][X] = {
                        "negative": (-1, 12), "bool": (True, 10), "float": (2., 9), "list": ([], 11)
                    }[failure]
                elif failure == "unresolved":
                    a["coverage"]["unresolved"][X] = None
                elif failure in ("blocked", "ownership_conflicts"):
                    a.setdefault(failure, []).append(X)
                else:
                    a["coverage"].setdefault(failure, []).append(X)
                proof = iv.receipt_evidence(a, WALLET)
                self.assertEqual(proof["splits"], {A: (0, 0)})
                self.assertEqual(proof["observed"], {A})
                _, _, bag, scope = anchor(a)
                self.assertIsNone(bag)
                self.assertIn(X, scope["blocked"])
                self.assertEqual(iv.covered({A, X}, scope), {A})

    def test_failed_scope_does_not_disappear_or_inherit_partial_numbers(self):
        for failure in ("stale", "absent_time", "wrong_source", "wrong_page",
                        "unknown", "bag", "stash", "manual"):
            with self.subTest(failure=failure):
                a = partial()
                a["coverage"]["scoped_bag"] = {X: 3}
                if failure == "stale":
                    a["coverage"]["partial_at"] = "1970-01-01T00:00:00+00:00"
                elif failure == "absent_time":
                    del a["coverage"]["partial_at"]
                elif failure == "wrong_source":
                    a["source"] = "essence"
                elif failure == "wrong_page":
                    a["coverage"]["panel"] = "currency"
                elif failure == "unknown":
                    a["unidentified"] = True
                elif failure == "manual":
                    a["partial_edit"] = True
                else:
                    del a[failure]
                self.assertFalse(iv.receipt_evidence(a, WALLET)["observed"])
                _, _, bag, scope = anchor(a)
                self.assertIsNone(bag)
                self.assertFalse(scope.get("scoped_bag"))
                self.assertFalse(scope["confirmed"])
                self.assertTrue({A, X} <= set(scope["blocked"]))
                self.assertNotIn("Other", scope["blocked"])

    def test_legacy_total_is_not_a_split_or_an_unobserved_zero(self):
        for audit in (None, {}):
            proof = iv.receipt_evidence(audit, WALLET)
            self.assertEqual(proof["observed"], {X, C})
            self.assertFalse(proof["blocked"] or proof["splits"])
        audit = dict(at=NOW, stash={X: 11}, bag={})
        self.assertEqual(iv.paired(audit, WALLET), {})
        self.assertEqual(iv.receipt_evidence(audit, WALLET)["observed"], {X})

    def test_malformed_optional_items_do_not_hide_context_or_invent_a_login(self):
        for login in (True, False):
            point = [{"id": "ok"}]
            trace = dict(seed="s", events=[dict(kind="login")] if login else [],
                         inventory_v1=point, bag_items={X: -1})
            out = iv.add_context({}, json.dumps(trace))
            self.assertNotIn("bag_items", out)
            self.assertEqual((out["inventory_v1"], out["seed"], out["login"]), (point, "s", login))

    def test_a_bad_whole_check_does_not_invalidate_its_good_sibling(self):
        full = dict(at=NOW, bag={X: -1, A: 0}, stash={X: 12, A: 0},
                    carried={}, coverage=dict(panel="currency", views={"currency": dict(at=NOW)}))
        self.assertIsNone(iv.paired(full, WALLET))
        _, _, bag, scope = anchor(full)
        self.assertIsNone(bag)
        self.assertEqual(iv.covered({A, C, X}, scope), {A})
        self.assertIn(X, scope["blocked"])
        self.assertNotIn(C, scope["blocked"])
        full["coverage"]["views"]["currency"]["at"] = "1970-01-01T00:00:00+00:00"
        self.assertFalse(iv.receipt_evidence(full, WALLET)["observed"])

    def test_unchanged_check_retains_legacy_and_verified_bags_only(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE currency_checks(first_utc,bag,coverage)")
            for i in range(4):
                at = f"2026-01-01T00:00:0{i}+00:00"
                page = dict(panel="currency", views=dict(currency=dict(at=at)))
                bad = dict(partial()["coverage"], scoped_bag={X: 11})
                db.execute("INSERT INTO currency_checks VALUES(?,?,?)", (
                    at, json.dumps({X: 11 if i < 3 else -1}),
                    (None, json.dumps(page), json.dumps(bad), json.dumps(page))[i]))
            _, events = iv.anchors(db, [], 0, 1e11, [])
        self.assertEqual([e[2] for e in events], [{X: 11}, {X: 11}, None, None])
        self.assertFalse(any(e[3].get("scoped_bag") for e in events[2:]))
        self.assertEqual(iv.first_checks({X: 11}, events[2:], {}), {})

    def test_bad_split_cannot_leave_a_booked_gain_provisional(self):
        def field(t, count):
            return dict(a=t, b=t+1, focus="foreground", code="field", scene="field", panel=None,
                        wallet="visible", bag=json.dumps(dict(stash=False, counts={X: count})))
        audit = partial()
        del audit["bag"][X]
        receipts = [(0, {X: 10, C: 7}, None), (4, WALLET, audit)]
        with closing(sqlite3.connect(":memory:")) as db:
            moves = iv.for_session(db, receipts, [field(1, 0), field(2, 1)], 1, 5, True)
        self.assertEqual(iv.adjusted(WALLET, moves), WALLET)
        self.assertEqual([(m["item"], m["delta"]) for m in iv.performance(receipts, moves, {})], [(X, 1)])

    def test_corrupt_audit_is_not_a_legacy_inventory(self):
        for raw in ("[1]", "null", "{"):
            _, wallet, audit = iv.receipt(dict(Event="Inventory", Timestamp=NOW, BalanceRead=raw),
                                           None, lambda row: WALLET)
            self.assertFalse(iv.receipt_evidence(audit, wallet)["observed"])
            self.assertIsNone(anchor(audit)[2])

    def test_hidden_stash_and_unreadable_identity_never_promote(self):
        a = partial()
        a["coverage"]["views"] = {"essence": {"stacks": {X: 2}}}
        self.assertEqual(iv.receipt_evidence(a, WALLET)["splits"], {A: (0, 0)})
        for when in (True, None, [], "bad"):
            a["at"] = a["coverage"]["partial_at"] = when
            self.assertFalse(iv.receipt_evidence(a, WALLET)["observed"])

    def test_mixed_sightings_leave_good_counts_and_login_intact(self):
        trace = dict(seed="same", events=[dict(kind="login")], bag_items={X: 1, A: True, C: -1})
        state = iv.add_context({}, json.dumps(trace))
        self.assertEqual(state["bag_items"], {X: 1})
        self.assertTrue(state["login"])
