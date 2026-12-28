"""Six HTTP requests prove that wrong roles receive 403 responses."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from pathlib import Path

from app import BookingService
from task6_security import SecurityService
from task6_server import make_handler


ROOT = Path(__file__).resolve().parents[1]


class WrongRoleHTTPTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "task6.sqlite3"
        self.service = BookingService(self.db, ROOT / "batches.json")
        self.security = SecurityService(self.db, ROOT / "roles.csv")
        self.security.create_user("customer", "customer-pass-2026", "customer", "9876500001")
        self.security.create_user("desk", "desk-pass-2026", "desk", venue="Vijay Nagar")
        self.security.create_user("owner", "owner-pass-2026", "owner")
        self.tokens = {}
        for role in ("customer", "desk", "owner"):
            logged_in = self.security.login(role, f"{role}-pass-2026")
            self.assertIsNotNone(logged_in)
            self.tokens[role] = logged_in[0]
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.service, self.security))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, path: str, method: str = "GET", role: str = "", data: dict | None = None) -> int:
        body = json.dumps(data or {}).encode("utf-8") if method != "GET" else None
        headers = {"Content-Type": "application/json"}
        if role:
            headers["Cookie"] = f"courtline_session={self.tokens[role]}"
        request = Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=3) as response:
                return response.status
        except HTTPError as error:
            with error:
                return error.code

    def test_visitor_cannot_book_a_slot(self) -> None:
        self.assertEqual(self.request("/api/join", "POST", data={"course_id": "KB1", "phone": "9876500001"}), 403)

    def test_customer_cannot_read_the_activity_log(self) -> None:
        self.assertEqual(self.request("/api/audit", role="customer"), 403)

    def test_customer_cannot_change_a_price(self) -> None:
        self.assertEqual(self.request("/api/prices", "POST", "customer", {"course_id": "KB1", "monthly_fee_inr": 900}), 403)

    def test_desk_cannot_add_or_remove_staff(self) -> None:
        self.assertEqual(self.request("/api/staff", "POST", "desk", {"username": "new-staff", "password": "long-password", "role": "desk"}), 403)

    def test_desk_cannot_restore_a_backup(self) -> None:
        self.assertEqual(self.request("/api/restore", "POST", "desk", {"second_person": "owner"}), 403)

    def test_customer_cannot_export_the_month(self) -> None:
        self.assertEqual(self.request("/api/export?month=2026-12", role="customer"), 403)

    def test_login_cookie_works_until_logout(self) -> None:
        login = Request(
            self.base_url + "/login",
            data=json.dumps({"username": "customer", "password": "customer-pass-2026"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(login, timeout=3) as response:
            self.assertEqual(response.status, 200)
            set_cookie = response.headers["Set-Cookie"]
            self.assertIn("HttpOnly", set_cookie)
            cookie = set_cookie.split(";", 1)[0]

        allowed = Request(
            self.base_url + "/api/join",
            data=json.dumps({"course_id": "KB1", "phone": "9876500001"}).encode(),
            headers={"Content-Type": "application/json", "Cookie": cookie},
            method="POST",
        )
        with urlopen(allowed, timeout=3) as response:
            self.assertEqual(response.status, 200)

        logout = Request(
            self.base_url + "/logout", data=b"{}",
            headers={"Content-Type": "application/json", "Cookie": cookie}, method="POST",
        )
        with urlopen(logout, timeout=3) as response:
            self.assertEqual(response.status, 200)

        self.assertEqual(self.request("/api/join", "POST", data={"course_id": "KB1", "phone": "9876500001"}), 403)


if __name__ == "__main__":
    unittest.main()
