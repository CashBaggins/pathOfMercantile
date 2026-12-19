"""Offline checks for the one-way history export and the SMB retry queue."""
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import archive_export as archive
import wealth


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "current.csv"
        self.share = self.root / "share"

    def test_exact_historical_rates_required(self):
        meta = dict(league="Test", start_utc="2026-01-01T00:00:00Z")
        (self.root / "league.json").write_text(json.dumps(meta))
        refs = self.root / "snapshots"
        refs.mkdir()
        def quote(day, rate):
            path = refs / f"2026010{day}T000000Z.json"
            path.write_text(json.dumps(dict(meta, checked_utc=f"2026-01-0{day}T00:00:00Z",
                                            divine_per_unit={"Exalted Orb":rate})))
        quote(2, .005)
        wealth.record(self.root, {"Exalted Orb":20}, "Reference",
                      when=datetime(2026, 1, 2, 1, tzinfo=timezone.utc))
        quote(3, .01)
        events = [json.loads(r[4]) for r in archive.wallet_records(self.root, "Test") if r[1]=="wealth"]
        self.assertEqual([float(event["TotalDiv"]) for event in events], [.1])
        quote(2, .007)
        with self.assertRaisesRegex(ValueError, "Cannot reproduce"):
            list(archive.wallet_records(self.root, "Test"))

    def test_queued_snapshot_survives_disconnection_and_repeated_sync(self):
        self.out.write_bytes(b"before")
        with self.assertRaises(FileNotFoundError):
            archive.stage(self.out, self.share, install=False)
        self.out.write_bytes(b"after")
        archive.stage(self.out, self.share)
        archive.stage(self.out, self.share, install=False)
        self.assertEqual(sorted(gzip.decompress(f.read_bytes()) for f in
                                (self.share/"inbox").glob("*.csv.gz")), [b"after", b"before"])
        self.assertEqual(list((self.root/"pending").iterdir()), [])

    def test_changed_script_or_damaged_packet_never_overwritten(self):
        self.out.write_bytes(b"original")
        archive.stage(self.out, self.share)
        remote = next((self.share/"inbox").glob("*.csv.gz"))
        remote.write_bytes(b"incomplete")
        with self.assertRaisesRegex(OSError, "readback mismatch"):
            archive.stage(self.out, self.share, install=False)
        self.assertTrue((self.root/"pending"/remote.name).exists())
        script = self.share / "archive.sh"
        script.write_bytes(b"custom")
        with self.assertRaisesRegex(ValueError, "Different deployment"):
            archive.stage(self.out, self.share)
        self.assertEqual(script.read_bytes(), b"custom")
        self.assertEqual(remote.read_bytes(), b"incomplete")

    def test_setup_reuses_staged_data_and_propagates_ssh_status(self):
        self.out.write_bytes(b"staged")
        archive.stage(self.out, self.share)
        with (patch.object(archive, "get_settings", return_value=SimpleNamespace(archive_share=self.share)),
              patch.object(archive, "export") as export,
              patch.object(archive.subprocess, "run") as ssh):
            ssh.return_value.returncode = 17
            self.assertEqual(archive.main(["--nas","setup"]), 17)
            export.assert_not_called()
            ssh.assert_called_once_with(["ssh","-t","-o","StrictHostKeyChecking=yes",
                "-o","HostKeyAlias=192.168.100.241","CashBaggins@192.168.0.34",
                "sudo bash /volume1/python_projects/path-of-mercantile-archive/archive.sh setup"])
            ssh.reset_mock()
            (self.share/"archive.sh").write_text("edited")
            with self.assertRaisesRegex(ValueError, "Different deployment"):
                archive.main(["--nas","setup"])
            ssh.assert_not_called()

    def test_desktop_sync_imports_only_after_successful_upload(self):
        with (patch.object(archive, "get_settings", return_value=SimpleNamespace(archive_share=self.share)),
              patch.object(archive, "BUNDLE", self.root), patch.object(archive, "FILES", ()),
              patch.object(archive, "export", side_effect=lambda p: p.write_bytes(b"updated")),
              patch.object(archive.subprocess, "run") as ssh):
            self.share.mkdir()
            self.assertEqual(archive.main(["--sync"]), 0)
            ssh.assert_not_called()
            ssh.return_value.returncode = 0
            self.assertEqual(archive.main(["--nas","sync"]), 0)
            self.assertEqual(ssh.call_args.args[0][-1], f"sudo bash {archive.REMOTE_SCRIPT} import")
            ssh.reset_mock()
            with patch.object(archive, "stage", side_effect=OSError("offline")), self.assertRaises(OSError):
                archive.main(["--nas","sync"])
            ssh.assert_not_called()

    def test_remote_arguments_are_limited_to_an_instant_or_backup_filename(self):
        stamp = "2026-12-19T00:31:30-06:00"
        dump = "backups/mercantile-20261219T071719Z-77.dump"
        self.assertEqual(archive.remote_action("at", stamp), ["at", stamp])
        self.assertEqual(archive.remote_action("verify", dump), ["verify", dump])
        for action, value in [("at", stamp[:-6]), ("at", None), ("verify","../"+dump),
                              ("verify",dump+" && id"), ("status", "extra")]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                archive.remote_action(action, value)
