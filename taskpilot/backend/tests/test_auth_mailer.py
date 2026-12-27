import json
import os
import socket
import unittest
from unittest.mock import patch

import auth_mailer


def public_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


class FakeResponse:
    status = 201
    def read(self, size=-1):
        return b'{"messageId":"test-message-id"}'


class FakeConnection:
    instances = []
    def __init__(self, host, address, *, timeout, context):
        self.host, self.address, self.timeout, self.context = host, address, timeout, context
        self.request_args = None
        self.closed = False
        self.__class__.instances.append(self)
    def request(self, method, path, body=None, headers=None):
        self.request_args = (method, path, json.loads(body.decode("utf-8")), headers)
    def getresponse(self):
        return FakeResponse()
    def close(self):
        self.closed = True


class AuthMailerTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "TASKPILOT_BREVO_API_KEY": "test-api-key",
            "TASKPILOT_AUTH_EMAIL_FROM": "verified@example.com",
            "TASKPILOT_AUTH_EMAIL_FROM_NAME": "TaskPilot",
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        FakeConnection.instances.clear()

    def test_sends_transactional_email_over_https_with_api_key_header(self):
        with patch.object(auth_mailer, "_resolve_public_addresses", return_value=["93.184.216.34"]), \
             patch.object(auth_mailer, "_PinnedHTTPSConnection", FakeConnection):
            auth_mailer.send_account_email("user@example.org", "Verify account", "Open this link")
        conn = FakeConnection.instances[0]
        method, path, payload, headers = conn.request_args
        self.assertEqual((method, path), ("POST", "/v3/smtp/email"))
        self.assertEqual(payload["sender"]["email"], "verified@example.com")
        self.assertEqual(payload["to"], [{"email": "user@example.org"}])
        self.assertEqual(payload["textContent"], "Open this link")
        self.assertEqual(headers["api-key"], "test-api-key")
        self.assertTrue(conn.closed)

    def test_missing_api_key_fails_closed(self):
        with patch.dict(os.environ, {"TASKPILOT_BREVO_API_KEY": ""}), \
             patch.object(auth_mailer, "_resolve_public_addresses") as resolve:
            with self.assertRaises(auth_mailer.AuthEmailError):
                auth_mailer.send_account_email("user@example.org", "Subject", "Body")
            resolve.assert_not_called()

    def test_private_provider_dns_is_rejected(self):
        with patch("auth_mailer.socket.getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.4", 443))
        ]):
            with self.assertRaises(auth_mailer.AuthEmailError):
                auth_mailer._resolve_public_addresses()

    def test_header_injection_and_invalid_recipient_are_rejected(self):
        with self.assertRaises(auth_mailer.AuthEmailError):
            auth_mailer.send_account_email("user@example.org", "Hi\\r\\nBcc: x@y.com", "Body")
        with self.assertRaises(auth_mailer.AuthEmailError):
            auth_mailer.send_account_email("bad\\r\\nBcc:x@y.com", "Subject", "Body")

    def test_oversized_body_is_rejected(self):
        with self.assertRaises(auth_mailer.AuthEmailError):
            auth_mailer.send_account_email("user@example.org", "Subject", "x" * 8001)


if __name__ == "__main__":
    unittest.main()
