"""Recorder ownership checks using synthetic fixtures and the mocked desktop."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import partial_journal
import partial_runtime as runtime
import test_paired_cells as harness


class ClockAndOwner(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "observations.sqlite3"
        self.db = self.enterContext(closing(sqlite3.connect(self.path, isolation_level=None)))
        self.db.execute("CREATE TABLE gold_sessions(id TEXT PRIMARY KEY,start REAL,seen REAL,ended REAL)")

    def visit(self, name, start, seen, end=None):
        self.db.execute("INSERT INTO gold_sessions VALUES(?,?,?,?)", (name, start, seen, end))

    def test_crashed_rows_stay_open_without_hiding_the_active_recorder(self):
        for i in range(4):
            self.visit(str(i), i * 10, i * 10 + 3)
        self.visit("finished", 45, 60, 60)
        self.visit("playing", 70, 80)
        self.db.execute("CREATE TABLE gold_recorder(session,owner,seq)")
        self.db.execute("INSERT INTO gold_recorder VALUES('playing','writer',4)")
        before = self.path.read_bytes()
        self.assertEqual(runtime._recorder(self.path, 81200), (("playing", 70, "writer"), ""))
        self.assertEqual(self.path.read_bytes(), before)

    def test_real_concurrency_and_closed_successor_cannot_resurrect_old_run(self):
        self.visit("open", 10, 99)
        self.visit("other", 94, 100)
        self.assertIn("ambiguous", runtime._recorder(self.path, 100000)[1])
        self.db.execute("UPDATE gold_sessions SET ended=100 WHERE id='other'")
        self.assertIn("superseded", runtime._recorder(self.path, 100001)[1])

    def test_capture_clock_guards_in_both_directions_and_legacy_schema(self):
        self.visit("legacy", 98, 100)
        for at in (97999, 105001):
            self.assertIsNone(runtime._session(self.path, at))
        for at in (98000, 100000, 105000):
            self.assertEqual(runtime._session(self.path, at), "legacy")
        self.db.execute("UPDATE gold_sessions SET seen=105.001")
        self.assertIsNone(runtime._session(self.path, 100000))
        self.db.execute("UPDATE gold_sessions SET seen=97")
        self.assertIsNone(runtime._session(self.path, 98000))

    def test_explicit_gap_is_half_open_and_does_not_poison_following_frames(self):
        self.visit("playing", 70, 82)
        self.db.execute("CREATE TABLE gold_states(session,start,stop,focus)")
        self.db.execute("INSERT INTO gold_states VALUES('playing',78,80,'unobserved')")
        self.db.execute("INSERT INTO gold_states VALUES('elsewhere',80,83,'unobserved')")
        self.assertEqual(runtime._session(self.path, 77999), "playing")
        self.assertIn("unobserved", runtime._recorder(self.path, 78000)[1])
        self.assertIsNone(runtime._session(self.path, 79999))
        self.assertEqual(runtime._session(self.path, 80000), "playing")

    def test_new_run_and_resume_with_inherited_heartbeat(self):
        self.visit("active", 20, 20)
        self.db.execute("CREATE TABLE gold_recorder(session,owner,seq)")
        self.db.execute("INSERT INTO gold_recorder VALUES('active','first',0)")
        self.assertEqual(runtime._session(self.path, 20000), "active")
        self.db.execute("UPDATE gold_sessions SET seen=24")
        self.db.execute("UPDATE gold_recorder SET owner='resumed', seq=0")
        self.assertIn("awaiting", runtime._recorder(self.path, 25000)[1])
        self.db.execute("UPDATE gold_sessions SET seen=25")
        self.db.execute("UPDATE gold_recorder SET seq=1")
        self.assertEqual(runtime._recorder(self.path, 25000)[0], ("active", 20, "resumed"))

    def test_missing_claim_and_missing_db_are_never_manufactured(self):
        self.visit("playing", 20, 27)
        self.db.execute("CREATE TABLE gold_recorder(session,owner,seq)")
        self.db.execute("INSERT INTO gold_recorder VALUES('prior','old',21)")
        self.assertIsNone(runtime._session(self.path, 27200))
        path = self.path.with_name("absent.sqlite3")
        with self.assertRaises(sqlite3.OperationalError):
            runtime._session(path, 27200)
        self.assertFalse(path.exists())


class ReaderContinuity(unittest.TestCase):
    """Same worker and reducer, with controlled clocks and no background I/O."""

    def setUp(self):
        self.fake = harness.PairedCapture()
        self.addCleanup(self.fake.doCleanups)
        self.fake.setUp()
        self.item = "Divine Orb"
        self.fake.draw(runtime.ct.FIXED[self.item])
        self.plan = runtime.plan("trial", {self.item: 1}, {})
        self.study = partial_journal.Study(self.plan, "automatic")
        with patch.object(runtime.Consumer, "__init__", return_value=None):
            self.worker = runtime.Worker(Path("unused"), "desktop", None, self.plan)
        self.seq = 0

    def sample(self, owner=None, *, use_db=False, session="active", interrupted="", status=None, error=None):
        self.seq += 1
        view = self.fake.read()
        frame = self.fake.p.current
        self.fake.p.current = None
        frame.utc_ms = frame.mono_ms = 100000 + self.seq * 150
        state = SimpleNamespace(previous=view, matches=self.seq, automatic=True,
                                prior_manual=False, pending=False, audit={"warnings": []},
                                checked=True, handled=view)
        status = status or ("full" if self.seq == 3 else "sampling")
        control = runtime.Control(f"desktop/{self.seq}", status, at_ms=frame.utc_ms)
        tick = runtime.Tick(frame, self.seq, state, control, self.plan, interrupted, interrupted == "panels closed")
        bound = ((session, 10, owner), "") if owner else (None, "ambiguous gameplay sessions")
        if use_db:
            raw, control, _ = self.worker._prepare(tick, None, None, 0)
        else:
            with patch.object(runtime, "_recorder", return_value=bound, side_effect=error):
                raw, control, _ = self.worker._prepare(tick, None, None, 0)
        self.last_packet = raw
        poll = partial_journal.parse(raw)
        return poll, control, self.study.apply(poll, control)

    def test_orphan_then_real_ambiguity_and_recovery_replay_from_disk(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.worker.db = root / "observations.sqlite3"
        with closing(sqlite3.connect(self.worker.db, isolation_level=None)) as db:
            db.executescript("""
                CREATE TABLE gold_sessions(id TEXT PRIMARY KEY,start REAL,seen REAL,ended REAL);
                CREATE TABLE gold_recorder(session TEXT PRIMARY KEY,owner TEXT,seq INTEGER);
                INSERT INTO gold_sessions VALUES('orphan',10,15,NULL), ('active',80,100,NULL);
                INSERT INTO gold_recorder VALUES('orphan','first',6), ('active','second',7);
            """)
            # Simulate a second writer becoming plausible, then a clean
            # handoff. Do not change the orphan's ended flag.
            with closing(partial_journal.Journal(root, self.plan, "automatic")) as journal:
                for n in range(5):
                    if n == 1:
                        db.execute("INSERT INTO gold_sessions VALUES('new',100.2,100.3,NULL)")
                        db.execute("INSERT INTO gold_recorder VALUES('new','third',1)")
                    if n == 2:
                        db.execute("UPDATE gold_sessions SET ended=100.35 WHERE id='active'")
                    _, control, _ = self.sample(use_db=True)
                    journal.append(self.last_packet, control)
            self.assertIsNone(db.execute("SELECT ended FROM gold_sessions WHERE id='orphan'").fetchone()[0])
        events = []
        result = partial_journal.verify(root, lambda _, p, c, r: events.append((p, c, r)))
        self.assertEqual(result["retained"], 5)
        self.assertEqual([p.session for p, _, _ in events], ["active", "unresolved", "new", "new", "new"])
        self.assertTrue(events[1][0].cells)
        self.assertEqual(events[1][2].kind, "gap")
        self.assertEqual(events[2][1].status, "unknown")
        self.assertEqual([r.items[self.item].status for _, _, r in events[2:]], ["stale", "stale", "rebase"])

    def test_same_session_resume_does_not_pool_character_observations(self):
        events = [self.sample(owner) for owner in ("first", "next", "next", "next")]
        self.assertEqual({p.session for p, _, _ in events}, {"active"})
        self.assertNotEqual(events[0][0].character, events[1][0].character)
        self.assertEqual(events[2][1].status, "unknown")
        self.assertEqual([r.items[self.item].status for _, _, r in events],
                         ["stale", "stale", "stale", "rebase"])
        self.assertEqual((self.worker.pairs, self.worker.identity_gaps), (4, 0))

    def test_identity_loss_retains_unlinked_facts_and_recovers_in_place(self):
        for _ in range(3):
            p, c, r = self.sample(None)
            self.assertEqual((p.session, p.guarded, c.status, r.kind),
                             ("unresolved", False, "unknown", "gap"))
            self.assertIn("ambiguous", p.veto)
            self.assertTrue(any(x.item == self.item for x in p.cells))
        restored = [self.sample("active") for _ in range(3)]
        self.assertEqual([r.items[self.item].status for _, _, r in restored],
                         ["stale", "stale", "rebase"])
        self.assertEqual((self.worker.pairs, self.worker.identity_gaps), (3, 3))
        self.assertIsNone(self.worker.latest["last_gap"])

    def test_ambiguous_departure_cannot_preserve_a_timing_comparison(self):
        self.sample("first")
        _, changed, _ = self.sample("new", interrupted="panels closed")
        self.assertEqual(changed.status, "unknown")
        self.sample("new")
        _, normal, _ = self.sample("new", interrupted="panels closed")
        self.assertEqual(normal.status, "closed")

    def test_busy_recorder_preserves_unlinked_cells_but_breaks_the_visit(self):
        before, _, _ = self.sample("writer")
        p, c, r = self.sample(None, error=sqlite3.OperationalError("locked"))
        self.assertEqual((p.session, p.guarded, c.status, r.kind), ("unresolved", False, "unknown", "gap"))
        self.assertTrue(p.cells)
        self.assertEqual(self.worker.latest["last_gap"], "recorder lookup: OperationalError")
        after, control, receipt = self.sample("writer")
        self.assertNotEqual(after.character, before.character)
        self.assertEqual(control.status, "unknown")
        self.assertEqual(receipt.items[self.item].status, "stale")

    def test_restart_and_source_veto_are_independent_of_session_lookup(self):
        self.sample("old")
        self.sample("old")
        _, c, _ = self.sample("other", session="new", status="failed")
        self.assertEqual(c.status, "unknown")
        p, c, r = self.sample(None, interrupted="panels closed")
        self.assertEqual((p.veto, c.status, r.kind), ("panels closed", "unknown", "gap"))
        self.assertFalse(p.cells)
        self.assertIn("ambiguous", self.worker.latest["last_gap"])
