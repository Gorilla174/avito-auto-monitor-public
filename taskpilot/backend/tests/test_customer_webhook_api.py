import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from starlette.requests import Request
from fastapi import HTTPException

import app as taskpilot
from tenant_auth import register_user


def make_request(body: dict) -> Request:
    raw = json.dumps(body).encode("utf-8")
    scope = {
        "type": "http", "asgi": {"version": "3.0"},
        "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/inbound/test",
        "raw_path": b"/api/inbound/test", "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "server": ("testserver", 443), "client": ("127.0.0.1", 12345),
    }
    sent = False
    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": raw, "more_body": False}
    return Request(scope, receive)


class CustomerWebhookApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = taskpilot.DB_PATH
        self.original_token = taskpilot.TELEGRAM_TOKEN
        self.original_sender = taskpilot.telegram_send_to_chat
        taskpilot.TELEGRAM_TOKEN = "test-token"
        taskpilot.DB_PATH = Path(self.temp_dir.name) / "webhook-api.sqlite3"
        taskpilot.init_db()
        self.deliveries = []
        taskpilot.telegram_send_to_chat = lambda chat, message: self.deliveries.append((chat, message))
        with taskpilot.db() as conn:
            self.owner = register_user(
                conn, "owner@example.com", "a-very-long-password-123", "Alpha"
            )
        self.workspace_id = self.owner["workspace_id"]
        self.user = {"id": self.owner["user_id"]}
        pairing = taskpilot.customer_telegram_pairing(self.workspace_id, self.user)
        taskpilot.handle_customer_telegram_connect(pairing["code"], 555111)
        self.hook = taskpilot.customer_webhook_create(
            self.workspace_id,
            taskpilot.WebhookCreateRequest(name="CRM leads"),
            self.user,
        )

    def tearDown(self):
        taskpilot.DB_PATH = self.original_db
        taskpilot.TELEGRAM_TOKEN = self.original_token
        taskpilot.telegram_send_to_chat = self.original_sender
        self.temp_dir.cleanup()

    def test_inbound_event_delivers_to_workspace_telegram_and_deduplicates(self):
        result = asyncio.run(taskpilot.receive_customer_webhook(
            self.hook["id"], make_request({"type": "lead.created", "lead_id": 42}),
            "Bearer " + self.hook["secret"], "event-42"
        ))
        self.assertEqual(result["status"], "delivered")
        self.assertEqual(len(self.deliveries), 1)
        self.assertEqual(self.deliveries[0][0], "555111")

        duplicate = asyncio.run(taskpilot.receive_customer_webhook(
            self.hook["id"], make_request({"type": "lead.created", "lead_id": 42}),
            "Bearer " + self.hook["secret"], "event-42"
        ))
        self.assertEqual(duplicate["status"], "duplicate")
        self.assertEqual(len(self.deliveries), 1)

    def test_configured_filter_and_template_control_notifications(self):
        taskpilot.customer_webhook_update(
            self.workspace_id, self.hook["id"],
            taskpilot.WebhookConfigRequest(
                filters={"event.type": "lead.created"},
                message_template="Новая заявка: {{lead.name}} · {{lead.phone}}"
            ), self.user
        )
        result = asyncio.run(taskpilot.receive_customer_webhook(
            self.hook["id"],
            make_request({"event": {"type": "lead.created"}, "lead": {"name": "Иван", "phone": "+7000"}}),
            "Bearer " + self.hook["secret"], "lead-1"
        ))
        self.assertEqual(result["status"], "delivered")
        self.assertEqual(self.deliveries[0][1], "Новая заявка: Иван · +7000")

    def test_non_matching_event_is_logged_without_telegram_delivery(self):
        taskpilot.customer_webhook_update(
            self.workspace_id, self.hook["id"],
            taskpilot.WebhookConfigRequest(filters={"event.type": "lead.created"}, message_template="{{payload}}"),
            self.user
        )
        result = asyncio.run(taskpilot.receive_customer_webhook(
            self.hook["id"], make_request({"event": {"type": "order.created"}}),
            "Bearer " + self.hook["secret"], "order-1"
        ))
        self.assertEqual(result["status"], "filtered")
        self.assertEqual(self.deliveries, [])
        events = taskpilot.customer_webhook_event_list(self.workspace_id, self.hook["id"], self.user)
        self.assertEqual(events[0]["outcome"], "filtered")

    def test_payload_over_16_kb_is_rejected(self):
        with self.assertRaises(HTTPException) as oversized:
            asyncio.run(taskpilot.receive_customer_webhook(
                self.hook["id"], make_request({"blob": "x" * 17000}),
                "Bearer " + self.hook["secret"], None
            ))
        self.assertEqual(oversized.exception.status_code, 413)

    def test_wrong_webhook_secret_is_rejected(self):
        with self.assertRaises(HTTPException) as denied:
            asyncio.run(taskpilot.receive_customer_webhook(
                self.hook["id"], make_request({"event": "x"}), "Bearer wrong", None
            ))
        self.assertEqual(denied.exception.status_code, 401)

    def test_webhook_revoke_prevents_future_delivery(self):
        taskpilot.customer_webhook_revoke(self.workspace_id, self.hook["id"], self.user)
        with self.assertRaises(HTTPException) as denied:
            asyncio.run(taskpilot.receive_customer_webhook(
                self.hook["id"], make_request({"event": "x"}),
                "Bearer " + self.hook["secret"], None
            ))
        self.assertEqual(denied.exception.status_code, 401)
        self.assertEqual(self.deliveries, [])

    def test_webhook_secret_is_not_in_listing(self):
        rows = taskpilot.customer_webhook_list(self.workspace_id, self.user)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("secret", rows[0])
        self.assertNotIn("secret_hash", rows[0])


if __name__ == "__main__":
    unittest.main()
