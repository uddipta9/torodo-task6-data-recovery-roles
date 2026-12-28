"""Restore a database copy after a second person confirms the operation."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.db_tools import restore_database  # noqa: E402
from task6_security import SecurityService  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Restore Courtline after a witnessed confirmation.")
    parser.add_argument("--backup", type=Path, default=ROOT / "backups" / "booking-backup.sqlite3")
    parser.add_argument("--db", type=Path, default=ROOT / "booking.sqlite3")
    args = parser.parse_args()
    operator = input("Operator username: ")
    second_person = input("Second person's username (must be different): ")
    security = SecurityService(args.db)
    if security.role_for(operator) != "owner":
        raise SystemExit("Only an owner account can restore the database.")
    if not security.user_exists(second_person) or operator.strip().casefold() == second_person.strip().casefold():
        raise SystemExit("Enter a different existing account holder as the second person.")
    safety_copy = restore_database(args.backup, args.db, operator, second_person)
    print("Restore complete.")
    if safety_copy:
        print(f"Pre-restore safety copy: {safety_copy}")
    security.audit(operator, "restore_backup", str(args.backup), {"second_person": second_person})


if __name__ == "__main__":
    main()
