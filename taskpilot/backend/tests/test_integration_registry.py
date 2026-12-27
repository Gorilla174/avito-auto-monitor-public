import unittest

from integration_registry import (
    ACTION_REGISTRY, public_registry, validate_registered_action,
    execute_registered_action,
)


class IntegrationRegistryTests(unittest.TestCase):
    def test_registry_lists_current_and_planned_capabilities(self):
        registry = public_registry()
        actions = {item["type"]: item for item in registry["actions"]}
        self.assertTrue(actions["telegram_message"]["available"])
        self.assertTrue(actions["log"]["available"])
        self.assertFalse(actions["email_send"]["available"])
        self.assertFalse(actions["http_request"]["available"])
        self.assertNotIn("executor", actions["telegram_message"])

    def test_unavailable_and_unknown_actions_are_rejected(self):
        for action in (
            {"type": "email_send", "message": "hello"},
            {"type": "http_request", "url": "https://example.com"},
            {"type": "python", "code": "print(1)"},
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                validate_registered_action(action)

    def test_action_schema_rejects_unknown_fields_and_bad_types(self):
        with self.assertRaises(ValueError):
            validate_registered_action({"type": "telegram_message", "message": "ok", "chat_id": "other"})
        with self.assertRaises(ValueError):
            validate_registered_action({"type": "telegram_message", "message": 123})
        with self.assertRaises(ValueError):
            validate_registered_action({"type": "telegram_message", "message": ""})

    def test_telegram_dry_run_never_sends(self):
        calls = []
        action = validate_registered_action({"type": "telegram_message", "message": "Hello {{name}}"})
        result = execute_registered_action(
            action, {"name": "Ada"}, dry_run=True, destination="123",
            render=lambda template, payload: template.replace("{{name}}", payload["name"]),
            send_telegram=lambda chat, message: calls.append((chat, message)),
        )
        self.assertEqual(result["status"], "would_send")
        self.assertEqual(result["message"], "Hello Ada")
        self.assertEqual(calls, [])

    def test_telegram_action_uses_injected_workspace_destination(self):
        calls = []
        action = validate_registered_action({"type": "telegram_message", "message": "Hello"})
        result = execute_registered_action(
            action, {}, dry_run=False, destination="workspace-chat",
            render=lambda template, payload: template,
            send_telegram=lambda chat, message: calls.append((chat, message)),
        )
        self.assertEqual(result["status"], "sent")
        self.assertEqual(calls, [("workspace-chat", "Hello")])

    def test_missing_telegram_connection_fails_closed(self):
        action = validate_registered_action({"type": "telegram_message", "message": "Hello"})
        with self.assertRaisesRegex(RuntimeError, "не подключён"):
            execute_registered_action(
                action, {}, dry_run=False, destination=None,
                render=lambda template, payload: template,
                send_telegram=lambda chat, message: None,
            )


if __name__ == "__main__":
    unittest.main()
