import json
import socket
import unittest
from unittest.mock import Mock

from outbound_http import OutboundRequestError, post_json


def dns_public(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


class FakeResponse:
    def __init__(self, status=200, body=b'{"ok":true}', content_type="application/json"):
        self.status = status
        self.body = body
        self.content_type = content_type

    def read(self, size=-1):
        return self.body[:size]

    def getheader(self, name, default=""):
        return self.content_type if name.lower() == "content-type" else default


class FakeConnection:
    def __init__(self, host, ip, **kwargs):
        self.host, self.ip, self.kwargs = host, ip, kwargs
        self.request_args = None
        self.closed = False
        self.response = FakeResponse()

    def request(self, *args, **kwargs):
        self.request_args = (args, kwargs)

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class OutboundHTTPTests(unittest.TestCase):
    def test_posts_json_to_validated_pinned_ip(self):
        created = []
        def factory(host, ip, **kwargs):
            item = FakeConnection(host, ip, **kwargs)
            created.append(item)
            return item

        result = post_json(
            "https://api.example.com/events", {"event": "created"}, "secret-token",
            resolver=dns_public, connection_factory=factory,
            idempotency_key="taskpilot:job-123:0",
        )
        self.assertEqual(result, {"status": 200, "data": {"ok": True}})
        conn = created[0]
        self.assertEqual(conn.ip, "93.184.216.34")
        self.assertEqual(conn.request_args[0][0], "POST")
        headers = conn.request_args[1]["headers"]
        self.assertEqual(headers["Authorization"], "Bearer secret-token")
        self.assertEqual(headers["Idempotency-Key"], "taskpilot:job-123:0")
        self.assertTrue(conn.closed)

    def test_rejects_redirect_without_following_it(self):
        def factory(host, ip, **kwargs):
            conn = FakeConnection(host, ip, **kwargs)
            conn.response = FakeResponse(status=302, body=b"", content_type="text/plain")
            return conn
        with self.assertRaises(OutboundRequestError):
            post_json("https://api.example.com/events", {}, "token",
                      resolver=dns_public, connection_factory=factory)

    def test_rejects_private_dns_before_connect(self):
        called = []
        def factory(*args, **kwargs):
            called.append(True)
            return FakeConnection(*args, **kwargs)
        def private_dns(*args, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))]
        with self.assertRaises(OutboundRequestError):
            post_json("https://api.example.com/events", {}, "token",
                      resolver=private_dns, connection_factory=factory)
        self.assertEqual(called, [])

    def test_rejects_oversized_request(self):
        with self.assertRaises(OutboundRequestError):
            post_json("https://api.example.com/events", {"x": "a" * 70000}, "token",
                      resolver=dns_public, connection_factory=FakeConnection)

    def test_rejects_oversized_response(self):
        def factory(host, ip, **kwargs):
            conn = FakeConnection(host, ip, **kwargs)
            conn.response = FakeResponse(body=b"x" * (64 * 1024 + 1))
            return conn
        with self.assertRaises(OutboundRequestError):
            post_json("https://api.example.com/events", {}, "token",
                      resolver=dns_public, connection_factory=factory)


if __name__ == "__main__":
    unittest.main()
