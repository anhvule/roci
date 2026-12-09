"""Daily backup: VACUUM INTO roci-<date>.db, once a day, keep 14; `roci backup`."""

import io
import os
import sqlite3
import unittest

from roci.cli import main as cli_main
from roci.model import Event
from roci.runtime import backup
from roci.store import Store

from ._util import Clock, config, tmpdir


def names(folder):
    return sorted(os.listdir(folder))


class PureTest(unittest.TestCase):
    def test_to_remove_keeps_the_newest_and_ignores_other_files(self):
        days = [f"roci-2026-11-{d:02d}.db" for d in range(1, 21)]
        gone = backup.to_remove(days + ["notes.txt", "roci-latest.db"], keep=14)
        self.assertEqual(gone, [f"roci-2026-11-{d:02d}.db" for d in range(6, 0, -1)])
        self.assertEqual(backup.to_remove(days[:3], keep=14), [])

    def test_local_day_follows_the_zone(self):
        from zoneinfo import ZoneInfo
        self.assertEqual(backup.local_day("2026-11-22T23:30:00Z", ZoneInfo("Asia/Ho_Chi_Minh")), "2026-11-23")
        self.assertEqual(backup.local_day("2026-11-22T23:30:00Z", ZoneInfo("UTC")), "2026-11-22")


class StoreBackupTest(unittest.TestCase):
    def setUp(self):
        self.dir = tmpdir(self)
        self.store = Store.open(os.path.join(self.dir, "roci.db"))
        self.addCleanup(self.store.close)
        self.store.append(Event("tick", {}, source="test", key="t1"))
        self.folder = os.path.join(self.dir, "backups")

    def test_vacuum_into_is_a_readable_copy(self):
        path = backup.daily_backup(self.store, self.folder, "2026-11-22")
        self.assertEqual(path, os.path.join(self.folder, "roci-2026-11-22.db"))
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        c.close()
        self.assertFalse(os.path.exists(path + ".tmp"))

    def test_once_a_day_and_rotation_to_14(self):
        for d in range(1, 18):
            self.assertIsNotNone(backup.daily_backup(self.store, self.folder, f"2026-11-{d:02d}"))
        self.assertIsNone(backup.daily_backup(self.store, self.folder, "2026-11-17"))
        kept = names(self.folder)
        self.assertEqual(len(kept), 14)
        self.assertEqual(kept[0], "roci-2026-11-04.db")
        self.assertEqual(kept[-1], "roci-2026-11-17.db")

    def test_write_backup_replaces_the_days_file(self):
        backup.write_backup(self.store, self.folder, "2026-11-22")
        self.store.append(Event("tick", {}, source="test", key="t2"))
        path = backup.write_backup(self.store, self.folder, "2026-11-22")
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("SELECT count(*) FROM events").fetchone()[0], 2)
        c.close()

    def test_service_writes_on_its_first_check(self):
        cfg = config(f'state_dir = "{self.dir}"\n[schedule]\ntz = "UTC"\n')
        svc = backup.BackupService(self.store, cfg, clock=Clock("2026-11-22T10:00:00Z"))
        self.assertTrue(svc.run_once().endswith("roci-2026-11-22.db"))
        self.assertIsNone(svc.run_once())
        svc.clock = Clock("2026-11-23T00:01:00Z")
        self.assertTrue(svc.run_once().endswith("roci-2026-11-23.db"))

    def test_service_starts_and_stops(self):
        cfg = config(f'state_dir = "{self.dir}"\n')
        svc = backup.BackupService(self.store, cfg, check_s=60)
        svc.start()
        svc.stop()
        self.assertEqual(len(names(self.folder)), 1)

    def test_daemon_lists_the_backup_service(self):
        from roci.daemon import SERVICE_MODULES
        self.assertIn("roci.runtime.backup", SERVICE_MODULES)


class CliBackupTest(unittest.TestCase):
    def test_roci_backup_writes_the_days_file(self):
        d = tmpdir(self)
        with Store.open(os.path.join(d, "roci.db")) as st:
            st.append(Event("tick", {}, source="test", key="t1"))
        cfg = os.path.join(d, "roci.toml")
        with open(cfg, "w") as f:
            f.write(f'state_dir = "{d}"\n')
        out, err = io.StringIO(), io.StringIO()
        rc = cli_main(["backup", "--config", cfg], env={}, out=out, err=err)
        self.assertEqual(rc, 0, err.getvalue())
        [name] = names(os.path.join(d, "backups"))
        self.assertRegex(name, r"^roci-\d{4}-\d{2}-\d{2}\.db$")


if __name__ == "__main__":
    unittest.main()
