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
        self.assertTrue(actions["email_send"]["available"])
        self.assertTrue(actions["http_request"]["available"])
        self.assertNotIn("executor", actions["telegram_message"])

    def test_unavailable_and_unknown_actions_are_rejected(self):
        for action in (
            {"type": "python", "code": "print(1)"},
            {"type": "http_request", "connection_id": "x", "path": "events", "method": "DELETE"},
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


    def test_external_action_schemas_are_bounded_and_registered(self):
        email = validate_registered_action({
            "type": "email_send", "connection_id": "smtp-connection",
            "recipients": "a@example.com", "subject": "Hello", "body": "Body",
        })
        http = validate_registered_action({
            "type": "http_request", "connection_id": "api-connection", "path": "v1/events",
        })
        self.assertEqual(email["type"], "email_send")
        self.assertEqual(http["type"], "http_request")
        with self.assertRaises(ValueError):
            validate_registered_action({
                "type": "http_request", "connection_id": "api-connection",
                "path": "events", "headers": {"Authorization": "x"},
            })

    def test_external_action_uses_injected_workspace_executor(self):
        action = validate_registered_action({
            "type": "http_request", "connection_id": "api-connection", "path": "events",
        })
        calls = []
        result = execute_registered_action(
            action, {"event": "created"}, dry_run=True, destination=None,
            render=lambda template, payload: template,
            send_telegram=lambda chat, message: None,
            execute_integration=lambda item, payload, dry_run: calls.append(
                (item, payload, dry_run)
            ) or {"type": item["type"], "status": "would_send"},
        )
        self.assertEqual(result["status"], "would_send")
        self.assertEqual(calls, [(action, {"event": "created"}, True)])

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
