"""Synthetic review fixtures. Never import the recorder or a live database."""
import copy
import json
from datetime import datetime, timezone
import unittest

import gold_coverage as gc


def event(t, value, net=None):
    return dict(
        observed_utc=datetime.fromtimestamp(t, timezone.utc).isoformat(), balance=value, net=net
    )


def evidence(key, at, value, **changes):
    return dict(
        dict(id=key, at=at, session="s", source="test", balance=value, label=key), **changes
    )


class Tentative(unittest.TestCase):
    @staticmethod
    def point(t, value, n=1, *, first=None, owner="one", state="seen"):
        at = event(t, value)["observed_utc"]
        trace = dict(gold_v1=dict(first=first or at, at=at, value=value, n=n, state=state),
                     gold_window_v1=dict(last=at, run=owner, receipt=t+.02, reason="tick gap"))
        return dict(session="s", start=t+.02, stop=t+.02, focus="foreground",
                    wallet_state="visible", trace=json.dumps(trace))

    def test_zero_duration_and_repeated_values_stay_separate_from_events(self):
        first = self.point(10, 123)
        gap = dict(session="s", focus="unobserved", start=10.021, stop=21, trace=None)
        rows = [first, first, gap, self.point(21, 123), self.point(21.4, 123, 2,
                first=event(21, 123)["observed_utc"])]
        seen = gc.tentative("s", 1, 30, rows)
        self.assertEqual([(r["value"], r["n"]) for r in seen], [(123, 1), (123, 2)])
        self.assertTrue(all(p["evidence_only"] for p in seen))
        self.assertEqual(seen[1]["first"], event(21, 123)["observed_utc"])
        self.assertIsNone(gc.observation_edges("s", 1, 30, rows, []))
        rows.append(self.point(22, 123, 3, first=seen[1]["first"], state="confirmed"))
        self.assertEqual(gc.tentative("s", 1, 30, rows), seen[:1])

    def test_no_fallback_from_conflicts_missing_owner_or_bad_scope(self):
        p = self.point(10, 200)
        rows = [self.point(1, 9), p, self.point(10, 201), dict(p, session="other"),
                dict(self.point(11, 123), focus="background"),
                dict(self.point(12, 123), wallet_state="unknown"),
                self.point(13, 99, owner=None), self.point(14, 1, owner=[]),
                self.point(15, None, state="unreadable"), self.point(16, 0),
                self.point(20, 98)]
        result = gc.tentative("s", 2, 20, rows)
        self.assertEqual([e["value"] for e in result], [0])


class Coverage(unittest.TestCase):
    def test_delayed_open_and_activity_after_final_read(self):
        events = [event(10, 100), event(90, 114, 14)]
        states = [
            dict(a=0, b=15, focus="foreground", wallet="unreadable"),
            dict(a=15, b=94, focus="background", wallet="unknown"),
            dict(a=95, b=100, focus="foreground", wallet="visible"),
        ]
        v = gc.describe(0, 100, events, states, [])
        self.assertEqual((v["status"], v["net"], v["lead"], v["tail"]), ("partial", 14, 10, 10))
        self.assertEqual(v["before"]["unreadable"], 10)
        self.assertEqual(v["after"], dict(focus=5, background=4, unknown=1, unreadable=0))
        review = dict(
            id="s",
            start=0,
            end=100,
            gold_coverage=v,
            changes=[dict(seq=4, a=20, b=90, net=14, balance=114)],
        )
        original = copy.deepcopy(review)
        corrected = gc.bridge(
            review, opening=evidence("before", 2, 120), closing=evidence("after", 97, 119)
        )
        self.assertEqual((corrected["before"], corrected["after"], corrected["net"]), (-20, 5, -1))
        self.assertEqual(review, original)
        self.assertIsNone(gc.bridge(review, closing=evidence("after", 97, 119))["before"])

    def test_genuinely_flat_measured_period_and_quiet_tail(self):
        rows = [event(0, 0), event(40, 0, 0)]
        v = gc.describe(
            0,
            100,
            rows,
            [
                dict(a=0, b=40, focus="foreground", wallet="visible"),
                dict(a=40, b=100, focus="background", wallet="unknown"),
            ],
            [],
        )
        self.assertEqual(v["net"], 0)
        self.assertEqual(v["after"]["background"], 60)
        self.assertEqual(v["after"]["focus"], 0)
        self.assertEqual(v["status"], "partial")
        self.assertEqual(gc.from_events(0, 40, rows)["status"], "bounded")
        # Neither a single sighting nor an idle span is a zero return.
        for observations in ([], [event(0, 0)]):
            self.assertIsNone(gc.from_events(0, 100, observations)["net"])

    def test_preserve_breaks_and_reject_cross_session_changes(self):
        for rows in (
            [(10, 10, -10), (20, 20, 10)],
            [(10, 10, None), (20, 20, None)],
            [(10, 10, None), (10, 20, 10), (20, 10, -10)],
            [(10, 10, None), (20, 20, 12), (21, 30, 8)],
            [(10, 10, None), (20, 20, 10), (18, 21, 1)],
            [(10, 10, None), (20, 20, 10), (80, 30, 10)],
        ):
            v = gc.interval(0, 40, rows)
            self.assertIsNone(v["net"])
            self.assertEqual(v["status"], "break")

    def test_replace_mixed_fees_once_across_gaps(self):
        changes = [
            dict(seq=11, a=12, b=35, net=-18, balance=82, mixed=True, away=True, panels=[]),
            dict(
                seq=12,
                a=36,
                b=60,
                net=11,
                balance=93,
                mixed=False,
                away=False,
                panels=["vendor", "exchange"],
            ),
        ]
        v = gc.describe(
            10, 60, [event(10, 100), event(35, 82, -18), event(60, 93, 11)], [], changes
        )
        self.assertEqual((v["mixed"], v["status"], v["net"]), (2, "bounded", -7))
        review = dict(id="s", start=10, end=60, gold_coverage=v, changes=changes)
        split = dict(seq=11, steps=[evidence("purchase", 14, 85), evidence("fee", 34, 82)])
        more = dict(seq=12, steps=[evidence("debit", 37, 78), evidence("residual", 60, 93)])
        result = gc.bridge(review, splits=[split, more])
        self.assertEqual(result["net"], -7)
        self.assertEqual(
            [p["delta"] for z in result["splits"].values() for p in z], [-15, -3, -4, 15]
        )
        for bad in (
            [split, split],
            [dict(seq=99, steps=more["steps"])],
            [dict(seq=11, steps=[evidence("wrong", 30, 80)])],
            [dict(seq=11, steps=[evidence("wrong", 30, 82, session="other")])],
            [dict(seq=11, steps=[evidence("wrong", 11, 82)])],
            [dict(seq=11, steps=[evidence("x", 13, 85), evidence("x", 14, 82)])],
        ):
            with self.assertRaises(ValueError):
                gc.bridge(review, splits=bad)
        for t in (9, 10, 20, 61):
            with self.assertRaises(ValueError):
                gc.bridge(review, opening=evidence("elsewhere", t, 1))
