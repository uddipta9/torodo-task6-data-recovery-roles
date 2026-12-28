"""Archive and restore drills keep booking rows recoverable."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import BookingService
from scripts.db_tools import backup_database, restore_database


ROOT = Path(__file__).resolve().parents[1]


class RecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "booking.sqlite3"
        self.service = BookingService(self.db, ROOT / "batches.json")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_archived_row_stays_and_can_be_restored(self) -> None:
        self.service.join("KB1", "9876500010", "Asha")
        connection = self.service._connect()
        try:
            entry_id = connection.execute("SELECT id FROM entries WHERE course_id = 'KB1'").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(self.service.archive_entry(entry_id)["result"], "archived")
        connection = self.service._connect()
        try:
            row = connection.execute("SELECT status FROM entries WHERE id = ?", (entry_id,)).fetchone()
            self.assertEqual(row["status"], "archived")
        finally:
            connection.close()
        self.assertIn(self.service.restore_archived_entry(entry_id)["result"], {"member", "waiting"})

    def test_backup_restore_needs_a_second_person_and_recovers_rows(self) -> None:
        self.service.join("KB1", "9876500011", "Bina")
        backup = Path(self.temp.name) / "booking-backup.sqlite3"
        backup_database(self.db, backup)
        with self.assertRaises(ValueError):
            restore_database(backup, self.db, "owner", "owner")
        connection = sqlite3.connect(self.db)
        try:
            connection.execute("DELETE FROM entries")
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(self.service.counts("KB1"), {"member": 0, "waiting": 0})
        safety = restore_database(backup, self.db, "owner", "desk")
        self.assertIsNotNone(safety)
        self.assertEqual(self.service.counts("KB1"), {"member": 1, "waiting": 0})


if __name__ == "__main__":
    unittest.main()
