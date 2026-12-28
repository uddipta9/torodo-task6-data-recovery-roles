"""Wipe a disposable database, restore it, and record the recovery time."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import BookingService  # noqa: E402
from scripts.db_tools import backup_database, restore_database  # noqa: E402


IST = timezone(timedelta(hours=5, minutes=30), "IST")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Task 6 loss-and-restore drill on a disposable database.")
    parser.add_argument("--report", type=Path, default=ROOT / "restore_drill_report.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="courtline-restore-drill-") as folder:
        database = Path(folder) / "drill.sqlite3"
        backup = Path(folder) / "booking-backup.sqlite3"
        service = BookingService(database)
        service.join("KB1", "9876500010", "Restore drill sample")
        expected = service.counts("KB1")
        backup_database(database, backup)

        started = time.monotonic()
        connection = sqlite3.connect(database)
        try:
            connection.execute("DELETE FROM entries")
            connection.commit()
        finally:
            connection.close()
        after_loss = BookingService(database).counts("KB1")
        if after_loss != {"member": 0, "waiting": 0}:
            raise SystemExit("The destructive part of the drill did not clear the sample bookings.")
        restore_database(backup, database, "owner", "desk")
        restored = BookingService(database).counts("KB1")
        elapsed_seconds = time.monotonic() - started
        if restored != expected:
            raise SystemExit(f"Restore check failed: expected {expected}, got {restored}.")

    report = {
        "completed_at": datetime.now(IST).isoformat(timespec="seconds"),
        "disposable_database": True,
        "bookings_before_loss": expected,
        "bookings_after_restore": restored,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "elapsed_minutes": round(elapsed_seconds / 60, 4),
        "result": "PASS",
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"PASS: {restored['member']} member and {restored['waiting']} waiting booking restored.")
    print(f"Recovery time: {report['elapsed_seconds']} seconds ({report['elapsed_minutes']} minutes).")
    print(f"Report: {args.report}")


if __name__ == "__main__":
    main()
