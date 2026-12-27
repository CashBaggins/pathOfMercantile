"""Synthetic receipt mutations. No capture, real session, or financial writes."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
import unittest

import inventory_value as iv


X, A, C = "Exalted Orb", "Orb of Annulment", "Chaos Orb"
NOW = "2026-01-01T00:00:00+00:00"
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
                    a["coverage"]["partial_at"] = "2025-12-31T23:59:59+00:00"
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
