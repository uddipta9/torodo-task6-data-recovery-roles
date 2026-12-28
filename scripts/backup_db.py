"""Make a consistent SQLite copy before maintenance."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.db_tools import backup_database  # noqa: E402
from task6_security import SecurityService  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a consistent Courtline database backup.")
    parser.add_argument("--db", type=Path, default=ROOT / "booking.sqlite3")
    parser.add_argument("--destination", type=Path, default=ROOT / "backups" / "booking-backup.sqlite3")
    args = parser.parse_args()
    actor = input("Owner username: ").strip()
    security = SecurityService(args.db)
    if security.role_for(actor) != "owner":
        raise SystemExit("Only an owner account can create the backup.")
    print(backup_database(args.db, args.destination))
    security.audit(actor, "backup_database", str(args.destination), {})


if __name__ == "__main__":
    main()
