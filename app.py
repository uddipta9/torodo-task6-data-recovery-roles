"""Small, dependency-free batch booking demo for Torodo Task 5."""

from __future__ import annotations

import html
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Iterator


ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "booking.sqlite3"
DEFAULT_BATCHES = ROOT / "batches.json"
# India does not observe daylight saving time, so the standard library's fixed
# UTC+05:30 offset keeps timestamps portable on Windows without tzdata.
INDIA_TZ = timezone(timedelta(hours=5, minutes=30), "IST")


def normalize_phone(phone: str) -> str:
    """Use the last ten digits, so common Indian formats identify one person."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) < 10:
        raise ValueError("Enter a phone number with at least ten digits.")
    return digits[-10:]


def minutes_since_midnight(value: str) -> int:
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


class BookingService:
    def __init__(self, db_path: str | Path = DEFAULT_DB, batches_path: str | Path = DEFAULT_BATCHES):
        self.db_path = Path(db_path)
        self.batches_path = Path(batches_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _now() -> str:
        return datetime.now(INDIA_TZ).isoformat(timespec="seconds")

    def initialize(self) -> None:
        batches = json.loads(self.batches_path.read_text(encoding="utf-8"))
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS courses (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    venue TEXT NOT NULL,
                    days_json TEXT NOT NULL,
                    starts TEXT NOT NULL,
                    ends TEXT NOT NULL,
                    places INTEGER NOT NULL CHECK (places > 0),
                    monthly_fee_inr INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS people (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    phone_last10 TEXT NOT NULL UNIQUE CHECK (length(phone_last10) = 10),
                    name TEXT NOT NULL DEFAULT 'Parent',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    course_id TEXT NOT NULL REFERENCES courses(id),
                    person_id INTEGER NOT NULL REFERENCES people(id),
                    status TEXT NOT NULL CHECK (status IN ('member', 'waiting', 'left', 'archived')),
                    joined_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    archived_from_status TEXT
                );

                CREATE UNIQUE INDEX IF NOT EXISTS entries_one_active_per_person
                    ON entries(course_id, person_id)
                    WHERE status IN ('member', 'waiting');

                CREATE INDEX IF NOT EXISTS entries_course_status_order
                    ON entries(course_id, status, joined_at, id);

                CREATE INDEX IF NOT EXISTS entries_person_status
                    ON entries(person_id, status);
                """
            )
            entry_columns = {row[1] for row in connection.execute("PRAGMA table_info(entries)")}
            if "archived_from_status" not in entry_columns:
                connection.execute("ALTER TABLE entries ADD COLUMN archived_from_status TEXT")
            for batch in batches:
                connection.execute(
                    """INSERT OR IGNORE INTO courses
                       (id, name, venue, days_json, starts, ends, places, monthly_fee_inr)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        batch["id"],
                        batch["name"],
                        batch["venue"],
                        json.dumps(batch["days"]),
                        batch["starts"],
                        batch["ends"],
                        int(batch["places"]),
                        int(batch.get("monthly_fee_inr", 0)),
                    ),
                )
        finally:
            connection.close()

    @staticmethod
    def _course_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "venue": row["venue"],
            "days": json.loads(row["days_json"]),
            "starts": row["starts"],
            "ends": row["ends"],
            "places": row["places"],
            "monthly_fee_inr": row["monthly_fee_inr"],
        }

    def courses(self) -> list[dict[str, Any]]:
        connection = self._connect()
        try:
            rows = connection.execute("SELECT * FROM courses ORDER BY id").fetchall()
            return [self._course_dict(row) for row in rows]
        finally:
            connection.close()

    @staticmethod
    def _time_clashes(course: sqlite3.Row, other: sqlite3.Row) -> bool:
        shared_days = set(json.loads(course["days_json"])) & set(json.loads(other["days_json"]))
        if not shared_days:
            return False
        return (
            minutes_since_midnight(course["starts"]) < minutes_since_midnight(other["ends"])
            and minutes_since_midnight(other["starts"]) < minutes_since_midnight(course["ends"])
        )

    def join(self, course_id: str, phone: str, name: str = "Parent") -> dict[str, Any]:
        normalized = normalize_phone(phone)
        clean_name = (name or "Parent").strip()[:80] or "Parent"
        now = self._now()

        with self._write_transaction() as connection:
            course = connection.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
            if course is None:
                raise ValueError("That batch does not exist.")

            connection.execute(
                "INSERT OR IGNORE INTO people (phone_last10, name, created_at) VALUES (?, ?, ?)",
                (normalized, clean_name, now),
            )
            person = connection.execute(
                "SELECT id, name FROM people WHERE phone_last10 = ?", (normalized,)
            ).fetchone()
            person_id = person["id"]

            active_entry = connection.execute(
                "SELECT id FROM entries WHERE course_id = ? AND person_id = ? "
                "AND status IN ('member', 'waiting')",
                (course_id, person_id),
            ).fetchone()
            if active_entry:
                return {"result": "already_in", "course_id": course_id}

            active_courses = connection.execute(
                """SELECT c.* FROM entries e JOIN courses c ON c.id = e.course_id
                   WHERE e.person_id = ? AND e.status IN ('member', 'waiting')""",
                (person_id,),
            ).fetchall()
            if any(self._time_clashes(course, other) for other in active_courses):
                return {"result": "time_clash", "course_id": course_id}

            members = connection.execute(
                "SELECT COUNT(*) FROM entries WHERE course_id = ? AND status = 'member'",
                (course_id,),
            ).fetchone()[0]
            waiting = connection.execute(
                "SELECT COUNT(*) FROM entries WHERE course_id = ? AND status = 'waiting'",
                (course_id,),
            ).fetchone()[0]
            status = "member" if members < course["places"] and waiting == 0 else "waiting"
            connection.execute(
                "INSERT INTO entries (course_id, person_id, status, joined_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (course_id, person_id, status, now, now),
            )

        if status == "member":
            return {"result": "member", "course_id": course_id}
        return {"result": f"waiting_{waiting + 1}", "course_id": course_id, "position": waiting + 1}

    def leave(self, course_id: str, phone: str) -> dict[str, Any]:
        normalized = normalize_phone(phone)
        now = self._now()
        with self._write_transaction() as connection:
            person = connection.execute(
                "SELECT id FROM people WHERE phone_last10 = ?", (normalized,)
            ).fetchone()
            if person is None:
                return {"result": "not_in", "course_id": course_id}
            entry = connection.execute(
                """SELECT id, status FROM entries WHERE course_id = ? AND person_id = ?
                   AND status IN ('member', 'waiting')""",
                (course_id, person["id"]),
            ).fetchone()
            if entry is None:
                return {"result": "not_in", "course_id": course_id}

            connection.execute(
                "UPDATE entries SET status = 'left', updated_at = ? WHERE id = ?",
                (now, entry["id"]),
            )
            promoted_name = None
            if entry["status"] == "member":
                first_waiting = connection.execute(
                    """SELECT e.id, p.name FROM entries e JOIN people p ON p.id = e.person_id
                       WHERE e.course_id = ? AND e.status = 'waiting'
                       ORDER BY e.joined_at, e.id LIMIT 1""",
                    (course_id,),
                ).fetchone()
                if first_waiting:
                    connection.execute(
                        "UPDATE entries SET status = 'member', updated_at = ? WHERE id = ?",
                        (now, first_waiting["id"]),
                    )
                    promoted_name = first_waiting["name"]
        return {"result": "left", "course_id": course_id, "promoted": promoted_name}

    def counts(self, course_id: str) -> dict[str, int]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS total FROM entries WHERE course_id = ? "
                "AND status IN ('member', 'waiting') GROUP BY status",
                (course_id,),
            ).fetchall()
            result = {"member": 0, "waiting": 0}
            for row in rows:
                result[row["status"]] = row["total"]
            return result
        finally:
            connection.close()

    def entry_context(self, entry_id: int) -> dict[str, Any] | None:
        connection = self._connect()
        try:
            row = connection.execute(
                """SELECT e.id, e.status, e.course_id, e.person_id, e.joined_at,
                          p.phone_last10, c.venue, c.starts, c.days_json
                   FROM entries e JOIN people p ON p.id = e.person_id
                   JOIN courses c ON c.id = e.course_id WHERE e.id = ?""",
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "id": row["id"], "status": row["status"], "course_id": row["course_id"],
                "person_id": row["person_id"], "phone": row["phone_last10"], "venue": row["venue"],
                "starts": row["starts"], "days": json.loads(row["days_json"]), "joined_at": row["joined_at"],
            }
        finally:
            connection.close()

    def archive_entry(self, entry_id: int) -> dict[str, Any]:
        now = self._now()
        with self._write_transaction() as connection:
            entry = connection.execute(
                "SELECT id, course_id, status FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()
            if entry is None or entry["status"] not in {"member", "waiting"}:
                raise ValueError("Only an active booking can be archived.")
            old_status = entry["status"]
            connection.execute(
                "UPDATE entries SET status = 'archived', archived_from_status = ?, updated_at = ? WHERE id = ?",
                (old_status, now, entry_id),
            )
            promoted = None
            if old_status == "member":
                first_waiting = connection.execute(
                    """SELECT id FROM entries WHERE course_id = ? AND status = 'waiting'
                       ORDER BY joined_at, id LIMIT 1""",
                    (entry["course_id"],),
                ).fetchone()
                if first_waiting:
                    connection.execute(
                        "UPDATE entries SET status = 'member', updated_at = ? WHERE id = ?",
                        (now, first_waiting["id"]),
                    )
                    promoted = first_waiting["id"]
        return {"result": "archived", "entry_id": entry_id, "promoted_entry_id": promoted}

    def restore_archived_entry(self, entry_id: int) -> dict[str, Any]:
        now = self._now()
        with self._write_transaction() as connection:
            entry = connection.execute(
                "SELECT id, course_id, person_id, archived_from_status FROM entries "
                "WHERE id = ? AND status = 'archived'", (entry_id,),
            ).fetchone()
            if entry is None:
                raise ValueError("That archived booking does not exist.")
            course = connection.execute(
                "SELECT places FROM courses WHERE id = ?", (entry["course_id"],)
            ).fetchone()
            members = connection.execute(
                "SELECT COUNT(*) FROM entries WHERE course_id = ? AND status = 'member'", (entry["course_id"],)
            ).fetchone()[0]
            waiting = connection.execute(
                "SELECT COUNT(*) FROM entries WHERE course_id = ? AND status = 'waiting'", (entry["course_id"],)
            ).fetchone()[0]
            previous = entry["archived_from_status"] or "waiting"
            status = "member" if previous == "member" and members < course["places"] and waiting == 0 else "waiting"
            connection.execute(
                "UPDATE entries SET status = ?, archived_from_status = NULL, joined_at = ?, updated_at = ? WHERE id = ?",
                (status, now, now, entry_id),
            )
        return {"result": status, "entry_id": entry_id}

    def update_price(self, course_id: str, new_price: int) -> dict[str, int | str]:
        if new_price < 0:
            raise ValueError("Price cannot be negative.")
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT monthly_fee_inr FROM courses WHERE id = ?", (course_id,)
            ).fetchone()
            if row is None:
                raise ValueError("That batch does not exist.")
            old_price = row["monthly_fee_inr"]
            connection.execute(
                "UPDATE courses SET monthly_fee_inr = ? WHERE id = ?", (new_price, course_id)
            )
        return {"course_id": course_id, "old_price": old_price, "new_price": new_price}

    def parent_snapshot(self, phone: str = "") -> list[dict[str, Any]]:
        normalized = normalize_phone(phone) if phone.strip() else None
        connection = self._connect()
        try:
            person = None
            if normalized:
                person = connection.execute(
                    "SELECT id FROM people WHERE phone_last10 = ?", (normalized,)
                ).fetchone()
            rows = connection.execute("SELECT * FROM courses ORDER BY id").fetchall()
            output: list[dict[str, Any]] = []
            for course in rows:
                members = connection.execute(
                    "SELECT COUNT(*) FROM entries WHERE course_id = ? AND status = 'member'",
                    (course["id"],),
                ).fetchone()[0]
                user_status = None
                if person:
                    entry = connection.execute(
                        """SELECT id, status FROM entries WHERE course_id = ? AND person_id = ?
                           AND status IN ('member', 'waiting')""",
                        (course["id"], person["id"]),
                    ).fetchone()
                    if entry:
                        if entry["status"] == "member":
                            user_status = "member"
                        else:
                            place = connection.execute(
                                """SELECT COUNT(*) FROM entries WHERE course_id = ? AND status = 'waiting'
                                   AND id <= ?""",
                                (course["id"], entry["id"]),
                            ).fetchone()[0]
                            user_status = f"waiting_{place}"
                item = self._course_dict(course)
                item["members"] = members
                item["free_places"] = max(course["places"] - members, 0)
                item["user_status"] = user_status
                output.append(item)
            return output
        finally:
            connection.close()

    def office_snapshot(self, show_full: bool = False, today_only: bool = False) -> list[dict[str, Any]]:
        connection = self._connect()
        try:
            courses = connection.execute("SELECT * FROM courses ORDER BY id").fetchall()
            output: list[dict[str, Any]] = []
            today = datetime.now(INDIA_TZ).strftime("%a")
            for course in courses:
                if today_only and today not in json.loads(course["days_json"]):
                    continue
                groups: dict[str, list[dict[str, str]]] = {"member": [], "waiting": []}
                rows = connection.execute(
                    """SELECT e.status, e.joined_at, p.name, p.phone_last10
                       FROM entries e JOIN people p ON p.id = e.person_id
                       WHERE e.course_id = ? AND e.status IN ('member', 'waiting')
                       ORDER BY CASE e.status WHEN 'member' THEN 0 ELSE 1 END, e.joined_at, e.id""",
                    (course["id"],),
                ).fetchall()
                for row in rows:
                    groups[row["status"]].append(
                        {
                            "name": row["name"],
                            "phone_hint": row["phone_last10"] if show_full else f"•••• {row['phone_last10'][-4:]}",
                            "joined_at": row["joined_at"],
                        }
                    )
                item = self._course_dict(course)
                item["members"] = groups["member"]
                item["waiting"] = groups["waiting"]
                output.append(item)
            return output
        finally:
            connection.close()


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)} · Courtline</title>
  <link rel="stylesheet" href="/static/style.css">
</head>
<body>
  <header class="site-header">
    <a class="brand" href="/" aria-label="Courtline home"><span class="brand-mark">C</span><span>Courtline</span></a>
    <nav><a href="/">Parent view</a><a href="/office">Office view</a><a href="/login">Sign in</a><form method="post" action="/logout"><button class="button-quiet" type="submit">Log out</button></form></nav>
    <span class="header-note">Vijay Nagar · Rau · Palasia</span>
  </header>
  <main>{body}</main>
  <footer>Batch places stay fair when every join is checked in one database transaction.</footer>
</body>
</html>"""


def render_parent(service: BookingService, phone: str, notice: str) -> str:
    try:
        courses = service.parent_snapshot(phone)
        lookup_error = ""
    except ValueError:
        courses = service.parent_snapshot("")
        lookup_error = '<p class="notice error">Enter at least ten phone digits to check a place.</p>'

    messages = {
        "member": "You have a place in this batch.",
        "left": "You left the batch. The next person, if any, moved up.",
        "already_in": "This phone number already has an active entry in this batch.",
        "time_clash": "This batch overlaps another active batch for this phone number.",
        "not_in": "There is no active entry for that phone number in this batch.",
        "invalid_phone": "Enter at least ten phone digits.",
    }
    message = messages.get(notice, "")
    if notice.startswith("waiting_"):
        message = f"You joined the waiting list at place {notice.removeprefix('waiting_')}."
    banner = f'<p class="notice">{esc(message)}</p>' if message else ""
    cards: list[str] = []
    for course in courses:
        days = " · ".join(course["days"])
        status = course["user_status"]
        status_html = f'<p class="you-status">Your place: <strong>{esc(status.replace("_", " "))}</strong></p>' if status else ""
        cards.append(
            f"""<article class="course-card">
              <div class="course-top"><span class="eyebrow">{esc(course['id'])} · {esc(course['venue'])}</span><span class="capacity">{course['free_places']} open / {course['places']} places</span></div>
              <h2>{esc(course['name'])}</h2>
              <p class="schedule">{esc(days)} <span>·</span> {esc(course['starts'])}–{esc(course['ends'])}</p>
              {status_html}
              <div class="course-actions">
                <form method="post" action="/join" class="join-form">
                  <input type="hidden" name="course_id" value="{esc(course['id'])}">
                  <label>Name<input name="name" maxlength="80" placeholder="Parent name"></label>
                  <label>Phone<input name="phone" type="tel" required placeholder="Last ten digits"></label>
                  <button type="submit">Join batch</button>
                </form>
                <form method="post" action="/leave" class="leave-form">
                  <input type="hidden" name="course_id" value="{esc(course['id'])}">
                  <label>Phone to leave<input name="phone" type="tel" required placeholder="Last ten digits"></label>
                  <button class="button-quiet" type="submit">Leave</button>
                </form>
              </div>
            </article>"""
        )

    body = f"""<section class="hero">
      <div><span class="eyebrow light">COMMUNITY SPORTS · BATCHES</span><h1>Find your place<br>on the court.</h1><p>Join a session with a free place, or take your spot at the end of a fair waiting list.</p></div>
      <div class="hero-stat"><span>6</span><small>weekly batches</small><i></i><span>1</span><small>phone = one person</small></div>
    </section>
    <section class="lookup-panel"><div><span class="eyebrow">YOUR PLACE</span><h2>Check your batch status</h2><p>Use the same phone number you used to join.</p></div>
      <form method="get" action="/" class="lookup-form"><label>Phone number<input type="tel" name="phone" value="{esc(phone)}" placeholder="+91 98765 43210"></label><button type="submit">Check place</button></form>
    </section>
    {lookup_error}{banner}
    <section class="section-heading"><div><span class="eyebrow">THIS MONTH</span><h2>Choose a batch</h2></div><p>Places are updated as people join and leave.</p></section>
    <section class="course-grid">{''.join(cards)}</section>"""
    return page("Parent view", body)


def render_office(service: BookingService, show_full: bool = False, today_only: bool = False, venue: str = "") -> str:
    cards: list[str] = []
    for course in service.office_snapshot(show_full=show_full, today_only=today_only):
        if venue and course["venue"] != venue:
            continue
        members = "".join(
            f'<li><span class="person-avatar">{esc(person["name"][:1].upper() or "P")}</span><span><strong>{esc(person["name"])}</strong><small>{esc(person["phone_hint"])}</small></span><em>Member</em></li>'
            for person in course["members"]
        ) or '<li class="empty-row">No members yet</li>'
        waiting = "".join(
            f'<li><span class="rank">{index:02d}</span><span><strong>{esc(person["name"])}</strong><small>{esc(person["phone_hint"])}</small></span><time>{esc(person["joined_at"].replace("T", " "))}</time></li>'
            for index, person in enumerate(course["waiting"], start=1)
        ) or '<li class="empty-row">The list is clear</li>'
        cards.append(
            f"""<article class="office-card">
              <div class="office-card-head"><div><span class="eyebrow">{esc(course['id'])} · {esc(course['venue'])}</span><h2>{esc(course['name'])}</h2><p>{esc(' · '.join(course['days']))} · {esc(course['starts'])}–{esc(course['ends'])}</p></div><span class="capacity">{len(course['members'])}/{course['places']} members</span></div>
              <div class="office-columns"><section><h3>Members <span>{len(course['members'])}</span></h3><ul>{members}</ul></section><section><h3>Waiting list <span>{len(course['waiting'])}</span></h3><ul>{waiting}</ul></section></div>
            </article>"""
        )
    body = f"""<section class="office-hero"><div><span class="eyebrow light">STAFF DESK</span><h1>Every place,<br>accounted for.</h1><p>Live member counts and a timestamped waiting list for every batch.</p></div><div class="office-badge"><span>OFFICE</span><strong>Daily<br>roster</strong><small>India time</small></div></section>
    <section class="section-heading"><div><span class="eyebrow">LIVE ROSTER</span><h2>Batch overview</h2></div><p>Waiting order follows the time each entry was created.</p></section>
    <section class="office-grid">{''.join(cards)}</section>"""
    return page("Office view", body)


def make_handler(service: BookingService, security: Any) -> type[BaseHTTPRequestHandler]:
    """Return the Task 6 handler; routes are protected in task6_server.py."""
    from task6_server import make_handler as protected_make_handler

    return protected_make_handler(service, security)

def main() -> None:
    from task6_server import main as task6_main

    task6_main()


if __name__ == "__main__":
    main()
