"""Synthetic complete records and split reads. No game, recording or real profile."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from campaign_gold import Context, initialize
import gameplay_log
from gold_sessions import Session


def record(body, tick=8, pid=5, stamp="2025/01/02 10:11:12", level="DEBUG"):
    return f"{stamp} {tick} ab12 [{level} Client {pid}] {body}\r\n".encode()


def hint(value=100, **kw):
    return record(f"Client-Safe Instance ID = {value}", **kw)


def entry(area="MapExample", **kw):
    return record(f'Generating level 70 area "{area}" with seed 123', **kw)


class InstanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "Client.txt"
        self.ctx = Context(self.path)
        self.ctx.pid = 5
        self.ctx.watch = "Hero"

    def append(self, data):
        with self.path.open("ab") as dst:
            dst.write(data)
        self.ctx.poll()
        return self.ctx.trace(False).get("events", [])

    def test_split_reads_delayed_generation_and_trace_delivery(self):
        pair = hint(4000000001) + entry()
        for chunk in (pair[:35], pair[35:len(hint(4000000001))], b"", pair[-len(entry()):-1]):
            self.assertEqual(self.append(chunk), [])
        self.assertFalse(self.ctx.crossings)
        events = self.append(b"\n")
        base = gameplay_log.parse(entry().rstrip(), "Hero")
        self.assertEqual(events, [dict(base, client_instance_id="4000000001")])
        self.assertEqual(self.append(b""), [])
        self.assertEqual(self.append(entry()), [base])
        self.assertEqual(list(gameplay_log.recover(self.path, 0, 2e9, "Hero")), events + [base])

    def test_adjacent_clock_step_and_printed_second_rollover(self):
        # Reproduce both observed clock-step shapes with synthetic records.
        before, after = "2025/01/02 23:59:59", "2025/01/03 00:00:00"
        expected = []
        for tick, delta, stamp in ((125, 15, before), (140, 16, before),
                                   (171, 0, after), (187, 16, after)):
            line = entry(tick=tick + delta, stamp=stamp)
            base = gameplay_log.parse(line.rstrip(), "Hero")
            self.assertEqual(self.append(hint(tick=tick, stamp=before) + line[:19]), [])
            expected.append(dict(base, client_instance_id="100"))
            self.assertEqual(self.append(line[19:]), expected[-1:])
        self.assertEqual(list(gameplay_log.recover(self.path, 0, 2e9, "Hero")), expected)

    def test_clock_discontinuities_and_conflicts_keep_the_generation(self):
        line = entry(tick=156)
        base = gameplay_log.parse(line.rstrip(), "Hero")
        for prefix in (
            hint(tick=171), hint(tick=125), hint(tick=155), hint(tick=0),
            hint(tick=140, stamp="2025/01/02 10:11:13"),
            hint(tick=140, stamp="2025/01/02 10:11:10"),
            hint(tick=140, stamp="2025/13/02 10:11:11"),
            hint(tick=140, pid=7), hint(tick=140) + record("interruption"),
            hint(tick=140) + hint(200, tick=156),
            hint(tick=156, stamp="2025/01/02 10:11:11") + hint(200, tick=156),
            hint(tick="9" * 5000), hint(tick=140)[:-7] + b"\n",
        ):
            with self.subTest(prefix=prefix[:80]):
                self.assertEqual(self.append(prefix + line), [base])

    def test_restart_and_rewritten_partial_do_not_reuse_a_hint(self):
        line = entry(tick=156)
        base = gameplay_log.parse(line.rstrip(), "Hero")
        self.assertEqual(self.append(hint(tick=140)), [])
        self.assertEqual(self.append(record("Connected to a.login.pathofexile2.com",
                                            tick=140, level="INFO") + line)[-1], base)
        self.assertEqual(self.append(hint(tick=140) + line[:16]), [])
        # Same file and size at the old offset, but the ID bytes have disappeared.
        self.path.write_bytes(b"x" * (self.ctx.offset - 17) + b"\n" + line)
        self.assertEqual(self.append(b""), [base])

    def test_no_identity_guess_or_entry_loss(self):
        base = gameplay_log.parse(entry().rstrip(), "Hero")
        for prefix in (
            b"", hint(pid=7), hint(tick=7), hint(stamp="2025/01/01 10:11:12"),
            hint() + b"\n", hint() + record("ignored"), hint(1) + hint(2),
            hint("17 words"), hint(-1), hint(0), hint("9" * 90),
            hint().split(b"ab12 ")[1], record("#Other: " + hint().decode().strip(), level="INFO"),
        ):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.append(prefix + entry()), [base])
        self.assertEqual(self.append(hint() + entry(pid=7) + entry()), [base])
        self.assertNotIn("client_instance_id", self.ctx.trace(False))

    def test_late_hint_never_rewrites_prior_entry_or_survives_an_interruption(self):
        self.path.write_bytes(entry() + hint())
        self.ctx.poll()
        self.path.unlink()
        self.ctx.poll()
        events = self.append(entry())
        self.assertEqual(events, [gameplay_log.parse(entry().rstrip(), "Hero")] * 2)
        self.assertEqual(self.append(hint(101) + entry())[0]["client_instance_id"], "101")

    def test_read_limit_between_id_and_entry_preserves_only_a_complete_pair(self):
        self.append(b"start\n")
        pair = hint() + entry()
        for cut in (1, len(hint()), len(hint()) + 23, len(pair) - 1):
            block = b"x" * (65535 - cut) + b"\n" + pair
            self.assertEqual(self.append(block), [])
            self.assertEqual(self.append(b"")[0]["client_instance_id"], "100")

    def test_death_same_layout_nested_visit_and_unchanged_controls(self):
        death = record(": Hero has been slain.", level="INFO")
        events = self.append(
            hint() + entry() + death + hint(101, tick=9) + entry(tick=9)
            + hint(200, tick=10) + entry("SideZone", tick=10)
            + hint(101, tick=11) + entry(tick=11)
        )
        self.assertEqual([e["kind"] for e in events], ["entry", "death", "entry", "entry", "entry"])
        self.assertEqual([e.get("client_instance_id") for e in events],
                         ["100", None, "101", "200", "101"])
        self.assertEqual(len(self.ctx.crossings), 4)
        self.assertEqual(self.append(record("[SCENE] Set Source [Atlas]", level="INFO")), [])
        revision = self.ctx.revision
        self.assertEqual(self.append(b""), [])
        self.assertEqual(self.ctx.revision, revision)
        self.assertEqual(self.ctx.code, "MapExample")
        self.assertEqual(self.ctx.seed, "123")
        self.assertNotIn("client_instance_id", self.ctx.trace(True))

    def test_login_and_intervening_events_break_adjacency(self):
        for body in ("Connected to test.login.pathofexile2.com", ": Hero has been slain.",
                     "[SCENE] Set Source [Atlas]"):
            events = self.append(hint() + record(body, level="INFO") + entry())
            self.assertEqual(events[-1]["kind"], "entry")
            self.assertTrue(all("client_instance_id" not in e for e in events))

    def test_no_stale_id_after_rotation_truncation_or_missing_file(self):
        for action in ("rotate", "truncate", "missing", "refill"):
            with self.subTest(action=action):
                self.assertEqual(self.append(hint() + entry()[:20]), [])
                if action == "rotate":
                    self.path.rename(self.path.with_suffix(".old"))
                elif action == "missing":
                    self.path.unlink()
                    self.ctx.poll()
                elif action == "truncate":
                    self.path.write_bytes(b"")
                    self.ctx.poll()
                else:
                    self.path.write_bytes(b"x" * (self.ctx.offset - 1) + b"\n")
                self.assertEqual(self.append(entry()), [gameplay_log.parse(entry().rstrip(), "Hero")])

    def test_clipped_initial_line_and_oversized_partial_cannot_supply_hint(self):
        suffix = hint() + entry()
        self.path.write_bytes(b"prefix" + suffix + b"\n" * (65536 - len(suffix)))
        self.assertNotIn("client_instance_id", self.append(b"")[0])
        self.assertEqual(self.append(b"z" * 4096 + hint()[:-1]), [])
        self.assertNotIn("client_instance_id", self.append(b"\n" + entry())[0])

    def test_session_floor_and_background_persistence(self):
        self.ctx.since = 2e9
        self.assertEqual(self.append(hint() + entry()), [])
        self.assertEqual(self.ctx.code, "MapExample")
        self.ctx.since = 0
        self.assertEqual(self.append(entry()), [gameplay_log.parse(entry().rstrip(), "Hero")])
        self.path.write_bytes(hint(1234) + entry() + entry(tick=9))
        ctx = Context(self.path)
        ctx.poll()
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        initialize(db)
        session = Session(db, 1)
        session.update(1, "background", "unknown", ctx, trace=ctx.trace(False))
        session.update(2, "foreground", "hidden", ctx, trace=ctx.trace(True))
        session.finish()
        traces = [json.loads(r[0]) for r in db.execute("SELECT trace FROM gold_states ORDER BY start")]
        self.assertEqual([e.get("client_instance_id") for t in traces for e in t.get("events", [])],
                         ["1234", None])
        self.assertTrue(all(t["version"] == 1 for t in traces))
