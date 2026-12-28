"""Password, session, audit, and role checks for the Task 6 demo."""

from __future__ import annotations

import csv
import json
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import bcrypt


ROOT = Path(__file__).resolve().parent
ROLE_FILE = ROOT / "roles.csv"
IST = timezone(timedelta(hours=5, minutes=30), "IST")
ACCOUNT_ROLES = {"customer", "desk", "owner"}


def read_role_matrix(path: str | Path = ROLE_FILE) -> dict[str, dict[str, str]]:
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    return {
        role: {row["action"].strip(): (row.get(role) or "no").strip().lower() for row in rows}
        for role in rows[0]
        if role != "action"
    }


def may(role: str, action: str, **context: Any) -> bool:
    """Evaluate the supplied CSV rule plus its own/venue/time limits."""
    matrix = context.pop("matrix", None) or read_role_matrix()
    rule = matrix.get(role, {}).get(action, "no")
    if rule in {"yes", "any"}:
        return True
    if rule == "no" or not rule:
        return False

    identity = str(context.get("identity", ""))
    target_identity = str(context.get("target_identity", ""))
    venue = str(context.get("venue", ""))
    target_venue = str(context.get("target_venue", ""))
    reason = str(context.get("reason", "")).strip()
    normalized = " ".join(rule.replace(",", " ").split())

    if normalized == "own":
        return bool(identity and target_identity and identity == target_identity)
    if normalized == "today only":
        return bool(context.get("today_only", False))
    if normalized == "own venue":
        return bool(venue and target_venue and venue == target_venue)
    if normalized == "with a second person":
        second = str(context.get("second_person", "")).strip()
        return bool(second and second.casefold() != identity.casefold())

    if normalized == "own until 6 hours before":
        return bool(
            identity
            and target_identity
            and identity == target_identity
            and float(context.get("hours_until", -1)) >= 6
        )
    if normalized == "any with a reason":
        return bool(reason)
    if normalized == "own venue with a reason":
        return bool(venue and target_venue and venue == target_venue and reason)
    if normalized == "own venue up to 15% lower":
        if not venue or not target_venue or venue != target_venue:
            return False
        old_price = int(context.get("old_price", -1))
        new_price = int(context.get("new_price", -1))
        return old_price >= 0 and old_price * 0.85 <= new_price <= old_price
    return False


class SecurityService:
    """SQLite account and audit store with revocable, in-memory sessions."""

    def __init__(self, db_path: str | Path, roles_path: str | Path = ROLE_FILE):
        self.db_path = Path(db_path)
        self.matrix = read_role_matrix(roles_path)
        self.sessions: dict[str, dict[str, str]] = {}
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path, isolation_level=None)) as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS accounts (
                       username TEXT PRIMARY KEY,
                       password_hash BLOB NOT NULL,
                       role TEXT NOT NULL,
                       phone_last10 TEXT NOT NULL DEFAULT '',
                       venue TEXT NOT NULL DEFAULT '',
                       created_at TEXT NOT NULL
                   )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS audit_log (
                       id INTEGER PRIMARY KEY AUTOINCREMENT,
                       created_at TEXT NOT NULL,
                       actor TEXT NOT NULL,
                       action TEXT NOT NULL,
                       target TEXT NOT NULL DEFAULT '',
                       details_json TEXT NOT NULL DEFAULT '{}'
                   )"""
            )

    @staticmethod
    def now() -> str:
        return datetime.now(IST).isoformat(timespec="seconds")

    def create_user(self, username: str, password: str, role: str, phone: str = "", venue: str = "") -> None:
        clean_username = username.strip().lower()
        if not clean_username or len(clean_username) > 80:
            raise ValueError("Username must contain 1 to 80 characters.")
        if role not in ACCOUNT_ROLES:
            raise ValueError("Role must be customer, desk, or owner.")
        if len(password) < 10:
            raise ValueError("Use a password with at least 10 characters.")
        phone_digits = "".join(character for character in phone if character.isdigit())
        phone_last10 = phone_digits[-10:] if len(phone_digits) >= 10 else ""
        hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12))
        try:
            with closing(sqlite3.connect(self.db_path, isolation_level=None)) as connection:
                connection.execute(
                    "INSERT INTO accounts (username, password_hash, role, phone_last10, venue, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (clean_username, hashed, role, phone_last10, venue.strip(), self.now()),
                )
        except sqlite3.IntegrityError as error:
            raise ValueError("That username already exists.") from error
        self.audit(clean_username, "create_user", clean_username, {"role": role, "venue": venue.strip()})

    def login(self, username: str, password: str) -> tuple[str, dict[str, str]] | None:
        clean_username = username.strip().lower()
        with closing(sqlite3.connect(self.db_path, isolation_level=None)) as connection:
            row = connection.execute(
                "SELECT username, password_hash, role, phone_last10, venue FROM accounts WHERE username = ?",
                (clean_username,),
            ).fetchone()
        if row is None or not bcrypt.checkpw(password.encode("utf-8"), bytes(row[1])):
            self.audit(clean_username or "visitor", "login_failed", "", {})
            return None
        actor = {"username": row[0], "role": row[2], "phone": row[3], "venue": row[4]}
        token = secrets.token_urlsafe(32)
        self.sessions[token] = actor
        self.audit(actor["username"], "login", "", {"role": actor["role"]})
        return token, actor

    def actor_for(self, token: str = "") -> dict[str, str]:
        if token and token in self.sessions:
            return self.sessions[token]
        return {"username": "visitor", "role": "visitor", "phone": "", "venue": ""}

    def logout(self, token: str) -> dict[str, str] | None:
        actor = self.sessions.pop(token, None)
        if actor:
            self.audit(actor["username"], "logout", "", {})
        return actor

    def can(self, actor: dict[str, str], action: str, **context: Any) -> bool:
        return may(actor.get("role", "visitor"), action, matrix=self.matrix, **context)

    def audit(self, actor: str, action: str, target: str = "", details: dict[str, Any] | None = None) -> None:
        with closing(sqlite3.connect(self.db_path, isolation_level=None)) as connection:
            connection.execute(
                "INSERT INTO audit_log (created_at, actor, action, target, details_json) VALUES (?, ?, ?, ?, ?)",
                (self.now(), actor, action, target, json.dumps(details or {}, sort_keys=True)),
            )

    def list_audit(self, venue: str = "") -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.db_path, isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT id, created_at, actor, action, target, details_json FROM audit_log ORDER BY id DESC"
            ).fetchall()
        events = [dict(row) for row in rows]
        for event in events:
            event["details"] = json.loads(event.pop("details_json"))
        if venue:
            events = [event for event in events if event["details"].get("venue") == venue]
        return events

    def user_exists(self, username: str) -> bool:
        with closing(sqlite3.connect(self.db_path, isolation_level=None)) as connection:
            return connection.execute("SELECT 1 FROM accounts WHERE username = ?", (username.strip().lower(),)).fetchone() is not None

    def role_for(self, username: str) -> str | None:
        with closing(sqlite3.connect(self.db_path, isolation_level=None)) as connection:
            row = connection.execute("SELECT role FROM accounts WHERE username = ?", (username.strip().lower(),)).fetchone()
        return str(row[0]) if row else None

    def remove_user(self, username: str, actor: str = "owner") -> bool:
        clean_username = username.strip().lower()
        with closing(sqlite3.connect(self.db_path, isolation_level=None)) as connection:
            cursor = connection.execute("DELETE FROM accounts WHERE username = ?", (clean_username,))
        if cursor.rowcount:
            for token, actor in list(self.sessions.items()):
                if actor["username"] == clean_username:
                    self.sessions.pop(token, None)
            self.audit(actor, "remove_staff", clean_username, {})
            return True
        return False
