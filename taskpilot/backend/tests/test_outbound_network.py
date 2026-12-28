import socket
import unittest
from unittest.mock import patch

from outbound_network import UnsafeDestination, validate_https_target, validate_redirect


def answer(ip):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]


class OutboundNetworkGuardTests(unittest.TestCase):
    def test_accepts_public_https_target(self):
        target = validate_https_target(
            "https://api.example.com/v1/events",
            resolver=lambda *a, **k: answer("93.184.216.34"),
        )
        self.assertEqual(target.hostname, "api.example.com")
        self.assertEqual(target.path, "/v1/events")
        self.assertEqual(target.addresses, ("93.184.216.34",))

    def test_rejects_non_https_and_nonstandard_port(self):
        for url in ("http://api.example.com", "https://api.example.com:8443"):
            with self.subTest(url=url), self.assertRaises(UnsafeDestination):
                validate_https_target(url, resolver=lambda *a, **k: answer("93.184.216.34"))

    def test_rejects_credentials_query_and_fragment(self):
        for url in (
            "https://user:pass@api.example.com/path",
            "https://api.example.com/path?token=x",
            "https://api.example.com/path#fragment",
        ):
            with self.subTest(url=url), self.assertRaises(UnsafeDestination):
                validate_https_target(url, resolver=lambda *a, **k: answer("93.184.216.34"))

    def test_rejects_private_loopback_and_link_local_dns_answers(self):
        for ip in ("127.0.0.1", "10.0.0.2", "169.254.169.254", "::1", "fc00::1"):
            with self.subTest(ip=ip), self.assertRaises(UnsafeDestination):
                validate_https_target(
                    "https://api.example.com",
                    resolver=lambda *a, **k: answer(ip),
                )

    def test_rejects_mixed_public_and_private_dns_answers(self):
        records = answer("93.184.216.34") + answer("10.0.0.8")
        with self.assertRaises(UnsafeDestination):
            validate_https_target("https://api.example.com", resolver=lambda *a, **k: records)

    def test_rejects_empty_or_failed_dns(self):
        with self.assertRaises(UnsafeDestination):
            validate_https_target("https://api.example.com", resolver=lambda *a, **k: [])
        with self.assertRaises(UnsafeDestination):
            validate_https_target(
                "https://api.example.com",
                resolver=lambda *a, **k: (_ for _ in ()).throw(OSError("dns")),
            )

    def test_redirect_is_revalidated(self):
        current = validate_https_target(
            "https://api.example.com/start",
            resolver=lambda *a, **k: answer("93.184.216.34"),
        )
        with self.assertRaises(UnsafeDestination):
            validate_redirect(
                current, "http://127.0.0.1/admin",
                resolver=lambda *a, **k: answer("127.0.0.1"),
            )


if __name__ == "__main__":
    unittest.main()
