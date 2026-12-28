"""HTTP routes with cookie login and a single CSV-backed authorization check."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sqlite3
from datetime import datetime, time, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from app import BookingService, INDIA_TZ, esc, normalize_phone, page, render_office, render_parent
from scripts.db_tools import restore_database
from task6_security import SecurityService


ROOT = Path(__file__).resolve().parent
BACKUP_PATH = ROOT / "backups" / "booking-backup.sqlite3"


def hours_until_course(service: BookingService, course_id: str) -> float:
    course = next((item for item in service.courses() if item["id"] == course_id), None)
    if course is None:
        return 0
    now = datetime.now(INDIA_TZ)
    start = time.fromisoformat(course["starts"])
    for offset in range(8):
        day = now.date() + timedelta(days=offset)
        if day.strftime("%a") not in course["days"]:
            continue
        scheduled = datetime.combine(day, start, tzinfo=INDIA_TZ)
        if scheduled >= now:
            return (scheduled - now).total_seconds() / 3600
    return 0


def _course_venue(service: BookingService, course_id: str) -> str:
    course = next((item for item in service.courses() if item["id"] == course_id), None)
    return course["venue"] if course else ""


def make_handler(service: BookingService, security: SecurityService) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "Courtline/2.0"

        def log_message(self, format: str, *args: Any) -> None:
            print(f"{self.log_date_time_string()} {format % args}")

        def _send(self, status: int, body: bytes, content_type: str, extra_headers: list[tuple[str, str]] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            for name, value in extra_headers or []:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value: dict[str, Any], headers: list[tuple[str, str]] | None = None) -> None:
            self._send(status, json.dumps(value).encode("utf-8"), "application/json; charset=utf-8", headers)

        def _read_data(self) -> dict[str, Any]:
            length = min(int(self.headers.get("Content-Length", "0")), 100_000)
            raw = self.rfile.read(length)
            if "application/json" in self.headers.get("Content-Type", ""):
                value = json.loads(raw.decode("utf-8") or "{}")
                return value if isinstance(value, dict) else {}
            return {key: values[-1] for key, values in parse_qs(raw.decode("utf-8")).items()}

        def _session_token(self) -> str:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except Exception:
                return ""
            return cookie.get("courtline_session").value if cookie.get("courtline_session") else ""

        def _actor(self) -> dict[str, str]:
            return security.actor_for(self._session_token())

        def _deny(self, message: str = "This role cannot do that.") -> None:
            if self.path.startswith("/api/"):
                self._json(403, {"error": "forbidden", "message": message})
            else:
                self._send(403, page("Forbidden", f'<section class="notice error"><h1>403</h1><p>{esc(message)}</p></section>').encode(), "text/html; charset=utf-8")

        def _allowed(self, actor: dict[str, str], action: str, **context: Any) -> bool:
            if security.can(actor, action, **context):
                return True
            self._deny()
            return False

        def _handle_join(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
            actor = self._actor()
            course_id = str(data.get("course_id", ""))
            phone = str(data.get("phone", ""))
            try:
                normalized = normalize_phone(phone)
            except ValueError as error:
                return 400, {"error": "invalid_request", "message": str(error)}
            venue = _course_venue(service, course_id)
            if not self._allowed(
                actor, "Book a slot", identity=actor["phone"], target_identity=normalized,
                venue=actor["venue"], target_venue=venue,
            ):
                return None
            try:
                result = service.join(course_id, phone, str(data.get("name", "Parent")))
            except ValueError as error:
                return 400, {"error": "invalid_request", "message": str(error)}
            security.audit(actor["username"], "book_slot", course_id, {"venue": venue, "result": result["result"]})
            code = 409 if result["result"] in {"already_in", "time_clash"} else 404 if result["result"] == "not_in" else 200
            return code, result

        def _handle_leave(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
            actor = self._actor()
            course_id = str(data.get("course_id", ""))
            phone = str(data.get("phone", ""))
            reason = str(data.get("reason", "")).strip()
            try:
                normalized = normalize_phone(phone)
            except ValueError as error:
                return 400, {"error": "invalid_request", "message": str(error)}
            venue = _course_venue(service, course_id)
            hours_until = hours_until_course(service, course_id) if actor["role"] == "customer" else 999
            if not self._allowed(
                actor, "Cancel a booking", identity=actor["phone"], target_identity=normalized,
                venue=actor["venue"], target_venue=venue, reason=reason, hours_until=hours_until,
            ):
                return None
            result = service.leave(course_id, phone)
            security.audit(actor["username"], "cancel_booking", course_id, {"venue": venue, "reason": reason})
            code = 404 if result["result"] == "not_in" else 200
            return code, result

        def _api_response(self, operation: str, data: dict[str, Any]) -> None:
            if operation == "join":
                result = self._handle_join(data)
            else:
                result = self._handle_leave(data)
            if result is not None:
                self._json(*result)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            actor = self._actor()
            if parsed.path == "/static/style.css":
                self._send(200, (ROOT / "static" / "style.css").read_bytes(), "text/css; charset=utf-8")
                return
            if parsed.path == "/login":
                body = """<section class="lookup-panel"><div><span class="eyebrow">ACCOUNT</span><h1>Sign in</h1><p>Use your account to book, work the desk, or manage the venue.</p></div><form method="post" action="/login" class="lookup-form"><label>Username<input name="username" required autocomplete="username"></label><label>Password<input name="password" type="password" required autocomplete="current-password"></label><button type="submit">Log in</button></form></section>"""
                self._send(200, page("Login", body).encode(), "text/html; charset=utf-8")
                return
            if parsed.path == "/" or parsed.path == "/api/courses":
                if not self._allowed(actor, "See free slots"):
                    return
                if parsed.path == "/api/courses":
                    self._json(200, {"courses": service.courses()})
                else:
                    markup = render_parent(service, query.get("phone", [""])[0], query.get("notice", [""])[0])
                    self._send(200, markup.encode(), "text/html; charset=utf-8")
                return
            if parsed.path == "/office":
                role = actor["role"]
                venue = actor["venue"]
                today_only = role == "desk"
                if not self._allowed(
                    actor, "See full phone numbers", venue=venue, target_venue=venue,
                    today_only=today_only,
                ):
                    return
                markup = render_office(service, show_full=True, today_only=today_only, venue=venue if role == "venue_manager" else "")
                self._send(200, markup.encode(), "text/html; charset=utf-8")
                return
            if parsed.path == "/api/audit":
                if not self._allowed(actor, "See the activity log", venue=actor["venue"], target_venue=actor["venue"]):
                    return
                events = security.list_audit(actor["venue"] if actor["role"] == "venue_manager" else "")
                self._json(200, {"events": events})
                return
            if parsed.path == "/api/export":
                month = query.get("month", [""])[0]
                if not self._allowed(actor, "Export a month of bookings", venue=actor["venue"], target_venue=actor["venue"]):
                    return
                if len(month) != 7 or month[4] != "-":
                    self._json(400, {"error": "invalid_request", "message": "Use month=YYYY-MM."})
                    return
                connection = service._connect()
                try:
                    rows = connection.execute(
                        """SELECT e.course_id, c.venue, p.name, p.phone_last10, e.status, e.joined_at
                           FROM entries e JOIN courses c ON c.id = e.course_id
                           JOIN people p ON p.id = e.person_id
                           WHERE substr(e.joined_at, 1, 7) = ? AND e.status IN ('member','waiting','archived')
                           ORDER BY e.joined_at, e.id""", (month,),
                    ).fetchall()
                finally:
                    connection.close()
                output = io.StringIO()
                writer = csv.writer(output)
                writer.writerow(["course_id", "venue", "name", "phone", "status", "joined_at"])
                for row in rows:
                    if actor["role"] == "venue_manager" and row["venue"] != actor["venue"]:
                        continue
                    writer.writerow(list(row))
                self._send(200, output.getvalue().encode(), "text/csv; charset=utf-8", [("Content-Disposition", f'attachment; filename="bookings-{month}.csv"')])
                return
            self._send(404, b"Not found", "text/plain; charset=utf-8")

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            try:
                data = self._read_data()
            except (ValueError, json.JSONDecodeError) as error:
                self._json(400, {"error": "invalid_request", "message": str(error)})
                return
            actor = self._actor()
            if parsed.path == "/login":
                logged_in = security.login(str(data.get("username", "")), str(data.get("password", "")))
                if logged_in is None:
                    self._json(401, {"error": "invalid_credentials"})
                    return
                token, person = logged_in
                cookie = f"courtline_session={token}; Path=/; HttpOnly; SameSite=Lax"
                if "application/json" in self.headers.get("Content-Type", ""):
                    self._json(200, {"username": person["username"], "role": person["role"]}, [("Set-Cookie", cookie)])
                else:
                    self.send_response(303)
                    self.send_header("Location", "/office" if person["role"] != "customer" else "/")
                    self.send_header("Set-Cookie", cookie)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                return
            if parsed.path == "/logout":
                token = self._session_token()
                security.logout(token)
                self._json(200, {"result": "logged_out"}, [("Set-Cookie", "courtline_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")])
                return
            if parsed.path in {"/api/join", "/join"}:
                result = self._handle_join(data)
                if result is None:
                    return
                code, value = result
                if parsed.path == "/join":
                    self.send_response(303)
                    self.send_header("Location", f"/?notice={value.get('result', 'invalid_phone')}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._json(code, value)
                return
            if parsed.path in {"/api/leave", "/leave"}:
                result = self._handle_leave(data)
                if result is None:
                    return
                code, value = result
                if parsed.path == "/leave":
                    self.send_response(303)
                    self.send_header("Location", f"/?notice={value.get('result', 'invalid_phone')}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._json(code, value)
                return
            if parsed.path.startswith("/api/entries/"):
                parts = parsed.path.strip("/").split("/")
                if len(parts) == 4 and parts[1] == "entries" and parts[3] in {"archive", "restore"}:
                    try:
                        entry_id = int(parts[2])
                    except ValueError:
                        self._json(404, {"error": "not_found"})
                        return
                    entry = service.entry_context(entry_id)
                    if entry is None:
                        self._json(404, {"error": "not_found"})
                        return
                    if parts[3] == "archive":
                        hours_until = hours_until_course(service, entry["course_id"]) if actor["role"] == "customer" else 999
                        allowed = self._allowed(
                            actor, "Cancel a booking", identity=actor["phone"], target_identity=entry["phone"],
                            venue=actor["venue"], target_venue=entry["venue"], reason=str(data.get("reason", "")),
                            hours_until=hours_until,
                        )
                        if not allowed:
                            return
                        try:
                            result = service.archive_entry(entry_id)
                        except ValueError as error:
                            self._json(409, {"error": "invalid_state", "message": str(error)})
                            return
                        security.audit(actor["username"], "archive_booking", str(entry_id), {"venue": entry["venue"], "reason": str(data.get("reason", ""))})
                    else:
                        allowed = self._allowed(
                            actor, "Book a slot", identity=actor["phone"], target_identity=entry["phone"],
                            venue=actor["venue"], target_venue=entry["venue"],
                        )
                        if not allowed:
                            return
                        try:
                            result = service.restore_archived_entry(entry_id)
                        except ValueError as error:
                            self._json(409, {"error": "invalid_state", "message": str(error)})
                            return
                        security.audit(actor["username"], "restore_archived_booking", str(entry_id), {"venue": entry["venue"]})
                    self._json(200, result)
                    return
            if parsed.path == "/api/prices":
                course_id = str(data.get("course_id", ""))
                course = next((item for item in service.courses() if item["id"] == course_id), None)
                if course is None:
                    self._json(404, {"error": "not_found"})
                    return
                try:
                    new_price = int(data.get("monthly_fee_inr", -1))
                except (TypeError, ValueError):
                    self._json(400, {"error": "invalid_request", "message": "Price must be an integer."})
                    return
                if not self._allowed(
                    actor, "Change a price", venue=actor["venue"], target_venue=course["venue"],
                    old_price=course["monthly_fee_inr"], new_price=new_price,
                ):
                    return
                result = service.update_price(course_id, new_price)
                security.audit(actor["username"], "change_price", course_id, {"venue": course["venue"], **result})
                self._json(200, result)
                return
            if parsed.path == "/api/staff":
                if not self._allowed(actor, "Add or remove staff"):
                    return
                try:
                    security.create_user(
                        str(data.get("username", "")), str(data.get("password", "")),
                        str(data.get("role", "")), str(data.get("phone", "")), str(data.get("venue", "")),
                    )
                except ValueError as error:
                    self._json(400, {"error": "invalid_request", "message": str(error)})
                    return
                self._json(201, {"result": "created"})
                return
            if parsed.path == "/api/restore":
                second_person = str(data.get("second_person", "")).strip()
                if not self._allowed(actor, "Restore a backup", identity=actor["username"], second_person=second_person):
                    return
                if not security.user_exists(second_person):
                    self._json(400, {"error": "invalid_confirmation", "message": "The second person must have an account."})
                    return
                try:
                    result = restore_database(BACKUP_PATH, service.db_path, actor["username"], second_person)
                except (OSError, ValueError, sqlite3.Error) as error:
                    self._json(400, {"error": "restore_failed", "message": str(error)})
                    return
                security.audit(actor["username"], "restore_backup", str(BACKUP_PATH.name), {"second_person": second_person})
                self._json(200, {"result": "restored", "safety_backup": result})
                return
            self._json(404, {"error": "not_found"})

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            actor = self._actor()
            if parsed.path.startswith("/api/staff/"):
                if not self._allowed(actor, "Add or remove staff"):
                    return
                username = parsed.path.removeprefix("/api/staff/").strip()
                if not username:
                    self._json(400, {"error": "invalid_request"})
                    return
                removed = security.remove_user(username, actor["username"])
                if not removed:
                    self._json(404, {"error": "not_found"})
                    return
                self._json(200, {"result": "removed"})
                return
            self._json(404, {"error": "not_found"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the authenticated Courtline Task 6 demo.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: localhost only)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=ROOT / "booking.sqlite3")
    args = parser.parse_args()
    service = BookingService(args.db)
    security = SecurityService(args.db)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(service, security))
    print(f"Courtline is running at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Courtline.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
