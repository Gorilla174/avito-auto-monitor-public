import socket
import unittest

from outbound_smtp import SMTPDeliveryError, send_email


def public_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", args[1]))]


class FakeSMTP:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.logged_in = False
        self.sent = None
        self.started_tls = False
        self.closed = False
    def __enter__(self): return self
    def __exit__(self, *args): self.closed = True
    def ehlo(self): return (250, b"ok")
    def starttls(self, context=None): self.started_tls = True
    def login(self, username, password): self.logged_in = True
    def send_message(self, message, **kwargs):
        self.sent = (message, kwargs)
        return {}


class SMTPTests(unittest.TestCase):
    def _send(self, **overrides):
        args = dict(
            host="smtp.example.com", port=587, sender_email="sender@example.com",
            username="user", password="secret", recipients=["client@example.org"],
            subject="Report", body="Hello", resolver=public_dns,
            smtp_factory=FakeSMTP,
        )
        args.update(overrides)
        return send_email(**args)

    def test_sends_with_starttls_and_authentication(self):
        created = []
        def factory(*args, **kwargs):
            item = FakeSMTP(*args, **kwargs)
            created.append(item)
            return item
        result = self._send(smtp_factory=factory)
        self.assertEqual(result, {"status": "sent", "recipients": 1})
        self.assertTrue(created[0].started_tls)
        self.assertTrue(created[0].logged_in)
        self.assertTrue(created[0].closed)

    def test_rejects_non_tls_and_unsupported_ports(self):
        with self.assertRaises(SMTPDeliveryError):
            self._send(use_tls=False)
        with self.assertRaises(SMTPDeliveryError):
            self._send(port=25)

    def test_rejects_private_dns_before_connect(self):
        def private_dns(*args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.4", 587))]
        called = []
        def factory(*args, **kwargs):
            called.append(True)
            return FakeSMTP(*args, **kwargs)
        with self.assertRaises(SMTPDeliveryError):
            self._send(resolver=private_dns, smtp_factory=factory)
        self.assertFalse(called)

    def test_rejects_header_injection_and_invalid_recipient(self):
        with self.assertRaises(SMTPDeliveryError):
            self._send(subject="Hello\r\nBcc: victim@example.com")
        with self.assertRaises(SMTPDeliveryError):
            self._send(recipients=["victim@example.com\r\nBcc: x@y.com"])

    def test_rejects_oversized_body_and_recipient_list(self):
        with self.assertRaises(SMTPDeliveryError):
            self._send(body="x" * 13000)
        with self.assertRaises(SMTPDeliveryError):
            self._send(recipients=["a@example.com"] * 11)


if __name__ == "__main__":
    unittest.main()
