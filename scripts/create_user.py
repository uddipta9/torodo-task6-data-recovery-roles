"""Create a customer, desk, or owner account interactively."""

from __future__ import annotations

import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import DEFAULT_DB  # noqa: E402
from task6_security import SecurityService  # noqa: E402


def main() -> None:
    username = input("Username: ").strip()
    role = input("Role (customer/desk/owner): ").strip().lower()
    phone = input("Phone number (required for customer, optional for staff): ").strip()
    venue = input("Venue (optional staff detail, for example Vijay Nagar): ").strip()
    password = getpass.getpass("Password (at least 10 characters): ")
    SecurityService(DEFAULT_DB).create_user(username, password, role, phone, venue)
    print(f"Created {username} ({role}) in {DEFAULT_DB}.")


if __name__ == "__main__":
    main()
