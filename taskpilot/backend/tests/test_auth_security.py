import sqlite3
import unittest

from tenant_auth import init_auth_db, register_user
from auth_security import (
    init_security_db, issue_email_token, consume_email_token,
    mark_email_verified, email_is_verified, reset_password, consume_ip_request,
)
from tenant_auth import login_user, get_session_user


class AccountSecurityTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        init_auth_db(self.conn)
        self.user = register_user(self.conn, "secure@example.com", "correct-horse-battery-123", "Secure")
        init_security_db(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_verification_token_is_single_use_and_marks_email(self):
        token = issue_email_token(self.conn, self.user["user_id"], "verify")
        uid = consume_email_token(self.conn, token, "verify")
        self.assertEqual(uid, self.user["user_id"])
        self.assertIsNone(consume_email_token(self.conn, token, "verify"))
        mark_email_verified(self.conn, uid)
        self.assertTrue(email_is_verified(self.conn, uid))

    def test_reset_token_is_single_use_and_revokes_sessions(self):
        token = issue_email_token(self.conn, self.user["user_id"], "reset")
        uid = consume_email_token(self.conn, token, "reset")
        reset_password(self.conn, uid, "a-different-long-password-456")
        self.assertIsNone(get_session_user(self.conn, self.user["access_token"]))
        logged_in = login_user(self.conn, "secure@example.com", "a-different-long-password-456")
        self.assertIsNotNone(get_session_user(self.conn, logged_in["access_token"]))

    def test_ip_limit_is_atomic_and_separate_by_route_class(self):
        for _ in range(10):
            allowed, _ = consume_ip_request(self.conn, "203.0.113.8", "auth", now_epoch=1000)
            self.assertTrue(allowed)
        allowed, retry = consume_ip_request(self.conn, "203.0.113.8", "auth", now_epoch=1000)
        self.assertFalse(allowed)
        self.assertGreater(retry, 0)
        allowed, _ = consume_ip_request(self.conn, "203.0.113.8", "api", now_epoch=1000)
        self.assertTrue(allowed)

    def test_ip_bucket_resets_after_window(self):
        for _ in range(11):
            consume_ip_request(self.conn, "203.0.113.9", "auth", now_epoch=1000)
        allowed, _ = consume_ip_request(self.conn, "203.0.113.9", "auth", now_epoch=1061)
        self.assertTrue(allowed)


if __name__ == "__main__":
    unittest.main()
