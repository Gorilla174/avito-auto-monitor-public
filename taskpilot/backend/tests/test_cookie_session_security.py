import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import Response
from starlette.requests import Request

import app as taskpilot
from tenant_auth import register_user
from auth_security import mark_email_verified


class CookieSessionSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_db = taskpilot.DB_PATH
        taskpilot.DB_PATH = Path(self.temp.name) / "security.sqlite3"
        taskpilot.init_db()

    def tearDown(self):
        taskpilot.DB_PATH = self.original_db
        self.temp.cleanup()

    def _request(self, method="GET", path="/api/auth/me", cookie="", headers=None):
        raw_headers = []
        if cookie:
            raw_headers.append((b"cookie", cookie.encode()))
        for key, value in (headers or {}).items():
            raw_headers.append((key.lower().encode(), value.encode()))
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": method, "scheme": "https", "path": path, "raw_path": path.encode(),
            "query_string": b"", "headers": raw_headers,
            "client": ("198.51.100.10", 12345), "server": ("taskpilot.test", 443),
        }
        return Request(scope)

    def test_existing_sqlite_database_is_backed_up_into_persistent_path(self):
        source = Path(self.temp.name) / "old" / "taskpilot.sqlite3"
        source.parent.mkdir()
        with sqlite3.connect(source) as conn:
            conn.execute("CREATE TABLE preserved (value TEXT NOT NULL)")
            conn.execute("INSERT INTO preserved VALUES ('existing-customer-data')")
        target = Path(self.temp.name) / "persistent" / "taskpilot.sqlite3"
        original_target, original_legacy = taskpilot.DB_PATH, taskpilot.LEGACY_DB_PATH
        try:
            taskpilot.DB_PATH = target
            taskpilot.LEGACY_DB_PATH = source
            taskpilot.prepare_persistent_database()
            with sqlite3.connect(target) as conn:
                self.assertEqual(conn.execute("SELECT value FROM preserved").fetchone()[0],
                                 "existing-customer-data")
                self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            taskpilot.DB_PATH = original_target
            taskpilot.LEGACY_DB_PATH = original_legacy

    def test_customer_session_is_read_only_from_httponly_cookie(self):
        with taskpilot.db() as conn:
            created = register_user(conn, "cookie@example.com", "correct-horse-battery-123", "Cookie Co")
            mark_email_verified(conn, created["user_id"])
        request = self._request(cookie="taskpilot_session=" + created["access_token"])
        self.assertEqual(taskpilot.require_customer_user(request)["id"], created["user_id"])
        bearer_only = self._request(headers={"Authorization":"Bearer " + created["access_token"]})
        with self.assertRaises(HTTPException) as denied:
            taskpilot.require_customer_user(bearer_only)
        self.assertEqual(denied.exception.status_code, 401)

    def test_session_cookie_is_httponly_secure_and_samesite_lax(self):
        response = Response()
        taskpilot._set_customer_cookies(response, "opaque-session-value")
        headers = response.headers.getlist("set-cookie")
        session = next(value for value in headers if value.startswith("taskpilot_session="))
        csrf = next(value for value in headers if value.startswith("taskpilot_csrf="))
        self.assertIn("httponly", session.lower())
        self.assertIn("secure", session.lower())
        self.assertIn("samesite=lax", session.lower())
        self.assertNotIn("httponly", csrf.lower())
        self.assertNotIn("opaque-session-value", csrf)

    def test_cookie_authenticated_mutation_requires_csrf_header(self):
        async def run():
            cookie = "taskpilot_session=opaque; taskpilot_csrf=csrf-secret"
            request = self._request("POST", "/api/test", cookie=cookie)
            async def next_response(_request):
                return Response("ok", status_code=200)
            blocked = await taskpilot.security_middleware(request, next_response)
            self.assertEqual(blocked.status_code, 403)
            allowed_request = self._request("POST", "/api/test", cookie=cookie,
                                            headers={"X-CSRF-Token":"csrf-secret"})
            allowed = await taskpilot.security_middleware(allowed_request, next_response)
            self.assertEqual(allowed.status_code, 200)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
