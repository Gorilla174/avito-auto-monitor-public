import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from tenant_auth import init_auth_db, register_user
from webhook_runtime import (
    init_webhook_db, create_webhook, get_webhook_for_auth, list_webhooks,
    disable_webhook, reserve_webhook_event, finish_webhook_event,
    list_webhook_events, recent_event_count, update_webhook_config,
    event_matches_filters, render_event_message,
)


class WebhookRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        init_auth_db(self.conn)
        self.owner = register_user(
            self.conn, "owner@example.com", "a-very-long-password-123", "Alpha"
        )
        self.now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        init_webhook_db(self.conn)
        self.webhook = create_webhook(
            self.conn, self.owner["workspace_id"], self.owner["user_id"],
            "CRM leads", self.now
        )

    def tearDown(self):
        self.conn.close()

    def test_secret_is_returned_once_and_verified(self):
        row = self.conn.execute(
            "SELECT secret_hash FROM workspace_webhooks WHERE id=?",
            (self.webhook["id"],)
        ).fetchone()
        self.assertNotEqual(row["secret_hash"], self.webhook["secret"])
        authenticated = get_webhook_for_auth(
            self.conn, self.webhook["id"], self.webhook["secret"]
        )
        self.assertEqual(authenticated["workspace_id"], self.owner["workspace_id"])
        self.assertIsNone(
            get_webhook_for_auth(self.conn, self.webhook["id"], "wrong-secret")
        )

    def test_idempotency_suppresses_duplicate_delivery(self):
        hook = get_webhook_for_auth(
            self.conn, self.webhook["id"], self.webhook["secret"]
        )
        event_id, duplicate = reserve_webhook_event(
            self.conn, hook, "crm-event-1", '{"lead":1}', self.now
        )
        self.assertFalse(duplicate)
        finish_webhook_event(self.conn, event_id, True)
        second_id, duplicate = reserve_webhook_event(
            self.conn, hook, "crm-event-1", '{"lead":1}', self.now + timedelta(seconds=2)
        )
        self.assertIsNone(second_id)
        self.assertTrue(duplicate)
        self.assertEqual(recent_event_count(self.conn, self.webhook["id"], self.now + timedelta(seconds=2)), 1)

    def test_duplicate_does_not_consume_rate_limit_quota(self):
        hook = get_webhook_for_auth(
            self.conn, self.webhook["id"], self.webhook["secret"]
        )
        first_id, _ = reserve_webhook_event(
            self.conn, hook, "same-event", "{}", self.now
        )
        finish_webhook_event(self.conn, first_id, True)
        for index in range(29):
            event_id, _ = reserve_webhook_event(
                self.conn, hook, f"other-{index}", "{}", self.now
            )
            finish_webhook_event(self.conn, event_id, True)

        duplicate_id, duplicate = reserve_webhook_event(
            self.conn, hook, "same-event", "{}", self.now + timedelta(seconds=30)
        )
        self.assertIsNone(duplicate_id)
        self.assertTrue(duplicate)
        self.assertEqual(
            recent_event_count(self.conn, self.webhook["id"], self.now + timedelta(seconds=30)),
            30,
        )

    def test_failed_idempotent_event_can_be_retried(self):
        hook = get_webhook_for_auth(
            self.conn, self.webhook["id"], self.webhook["secret"]
        )
        event_id, _ = reserve_webhook_event(
            self.conn, hook, "crm-event-2", '{"lead":2}', self.now
        )
        finish_webhook_event(self.conn, event_id, False, "TimeoutError")
        retry_id, duplicate = reserve_webhook_event(
            self.conn, hook, "crm-event-2", '{"lead":2}', self.now + timedelta(minutes=2)
        )
        self.assertEqual(retry_id, event_id)
        self.assertFalse(duplicate)
        finish_webhook_event(self.conn, retry_id, True)
        self.assertEqual(list_webhook_events(
            self.conn, self.owner["workspace_id"], self.webhook["id"]
        )[0]["status"], "delivered")

    def test_webhook_rate_limit_is_enforced(self):
        hook = get_webhook_for_auth(
            self.conn, self.webhook["id"], self.webhook["secret"]
        )
        for index in range(30):
            event_id, _ = reserve_webhook_event(
                self.conn, hook, f"event-{index}", "{}", self.now
            )
            finish_webhook_event(self.conn, event_id, True)
        with self.assertRaises(ValueError):
            reserve_webhook_event(
                self.conn, hook, "event-31", "{}", self.now + timedelta(seconds=30)
            )

    def test_event_filters_and_message_template_are_configurable(self):
        configured = update_webhook_config(
            self.conn, self.owner["workspace_id"], self.webhook["id"],
            {"event.type": "lead.created", "lead.status": "new"},
            "Новая заявка: {{lead.name}} · {{lead.phone}}"
        )
        self.assertEqual(configured["filters"]["event.type"], "lead.created")
        hook = get_webhook_for_auth(self.conn, self.webhook["id"], self.webhook["secret"])
        payload = {"event": {"type": "lead.created"}, "lead": {"name": "Иван", "phone": "+7000", "status": "new"}}
        self.assertTrue(event_matches_filters(payload, hook["filters"]))
        self.assertFalse(event_matches_filters({"event": {"type": "order.created"}}, hook["filters"]))
        self.assertEqual(render_event_message(hook["message_template"], hook["name"], payload), "Новая заявка: Иван · +7000")

    def test_webhook_template_rejects_unsupported_placeholders(self):
        with self.assertRaises(ValueError):
            update_webhook_config(self.conn, self.owner["workspace_id"], self.webhook["id"], {}, "{{bad key}}")

    def test_filtered_event_outcome_is_recorded(self):
        hook = get_webhook_for_auth(self.conn, self.webhook["id"], self.webhook["secret"])
        event_id, _ = reserve_webhook_event(self.conn, hook, "filtered-1", "{}", self.now)
        finish_webhook_event(self.conn, event_id, True, outcome="filtered")
        event = list_webhook_events(self.conn, self.owner["workspace_id"], self.webhook["id"])[0]
        self.assertEqual(event["status"], "delivered")
        self.assertEqual(event["outcome"], "filtered")

    def test_disabled_webhook_cannot_authenticate(self):
        self.assertTrue(disable_webhook(
            self.conn, self.owner["workspace_id"], self.webhook["id"]
        ))
        self.assertIsNone(get_webhook_for_auth(
            self.conn, self.webhook["id"], self.webhook["secret"]
        ))
        self.assertEqual(list_webhooks(self.conn, self.owner["workspace_id"])[0]["enabled"], 0)


if __name__ == "__main__":
    unittest.main()
