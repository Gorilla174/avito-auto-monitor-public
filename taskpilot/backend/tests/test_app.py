import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as taskpilot
import telegram_bot


class TaskPilotMvpTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = taskpilot.DB_PATH
        taskpilot.DB_PATH = Path(self.temp_dir.name) / "test.sqlite3"
        taskpilot.init_db()

    def tearDown(self):
        taskpilot.DB_PATH = self.original_db
        self.temp_dir.cleanup()

    def test_catalog_marks_supported_capabilities_available(self):
        items = taskpilot.catalog()
        available = [item["id"] for item in items if item["status"] == "available"]
        self.assertEqual(available, ["telegram_reminder", "webhook_notifications"])

    def test_customer_catalog_exposes_supported_features_as_available(self):
        items = taskpilot.customer_catalog({"id": "customer"})
        available = {item["id"] for item in items if item["status"] == "available"}
        self.assertEqual(available, {"telegram_reminder", "webhook_notifications"})

    def test_catalog_contains_business_automation_roadmap(self):
        items = taskpilot.catalog()
        self.assertEqual(len(items), 12)
        self.assertEqual(sum(item["status"] == "available" for item in items), 2)
        self.assertTrue(all(item.get("category") for item in items))
        self.assertTrue(all(item.get("workflow") for item in items))

    def test_create_and_execute_reminder_records_success(self):
        payload = taskpilot.TaskCreate(
            name="Daily check",
            task_type="telegram_reminder",
            message="Review new customer requests",
            interval_minutes=60
        )
        created = taskpilot.create_task(payload)
        self.assertEqual(created["status"], "active")

        with patch.object(taskpilot, "telegram_send") as send:
            taskpilot.execute_task(created["id"])

        send.assert_called_once()
        runs = taskpilot.task_runs(created["id"])
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], "success")

    def test_catalog_command_shows_available_and_planned_items(self):
        result = taskpilot.handle_github_command("/catalog")
        self.assertIn("КАТАЛОГ TASKPILOT", result)
        self.assertIn("Регулярные напоминания", result)
        self.assertIn("Доступно сейчас", result)
        self.assertIn("В разработке", result)
        self.assertIn("Остальные сценарии пока показаны как планы", result)

    def test_github_command_help_is_allowlisted(self):
        result = taskpilot.handle_github_command("/help")
        self.assertIn("/reminder", result)
        self.assertIn("/pause", result)

    def test_github_command_creates_reminder(self):
        result = taskpilot.handle_github_command(
            "/reminder 60 | Daily report | Send the daily report"
        )
        self.assertIn("Задача создана", result)
        with taskpilot.db() as conn:
            count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        self.assertEqual(count, 1)

    def test_github_command_rejects_unknown_commands(self):
        result = taskpilot.handle_github_command("python os.system('rm -rf /')")
        self.assertIn("Неизвестная команда", result)

    def test_unavailable_task_type_is_rejected(self):
        with self.assertRaises(ValueError):
            taskpilot.TaskCreate(
                name="Vehicle search",
                task_type="vehicle_monitor",
                message="Find cars",
                interval_minutes=60
            )

    def test_public_start_does_not_claim_legacy_operator_chat(self):
        update = {"message": {"chat": {"id": 987654, "type": "private"}, "text": "/start"}}
        with patch.object(telegram_bot, "_save_chat_id") as save, patch.object(telegram_bot, "_reply") as reply:
            telegram_bot._handle_update("test-token", update)
        save.assert_not_called()
        self.assertIn("/connect КОД", reply.call_args.args[2])

    def test_telegram_help_includes_catalog_and_honest_availability(self):
        update = {
            "message": {
                "chat": {"id": 12345},
                "text": "/help"
            }
        }
        with patch.object(telegram_bot, "_reply") as reply:
            telegram_bot._handle_update("test-token", update)
        reply.assert_called_once()
        help_text = reply.call_args.args[2]
        self.assertIn("/catalog", help_text)
        self.assertIn("15–43200 минут", help_text)
        self.assertIn("остальные сценарии каталога пока в разработке", help_text.lower())


    def _create_customer(self, email, workspace):
        from tenant_auth import register_user
        with taskpilot.db() as conn:
            return register_user(conn, email, "correct-horse-battery-123", workspace)

    def test_ai_usage_is_recorded_and_scoped_to_workspace(self):
        customer = self._create_customer("ai-usage@example.com", "AI Usage")
        result = {
            "planner": "llm_openrouter",
            "status": "ready",
            "usage": {
                "provider": "openrouter",
                "model": "openrouter/free",
                "input_tokens": 100,
                "output_tokens": 50,
                "total_tokens": 150,
                "cost_usd": 0.0025,
            },
        }
        with patch.object(taskpilot, "build_ai_plan", return_value=result):
            response = taskpilot.customer_plan_task(
                customer["workspace_id"],
                taskpilot.TaskPlanRequest(request="Проверять новые заявки каждый час"),
                {"id": customer["user_id"]},
            )
        self.assertEqual(response["usage"]["total_tokens"], 150)
        usage = taskpilot.customer_ai_usage(
            customer["workspace_id"], {"id": customer["user_id"]}
        )
        self.assertEqual(usage["totals"]["requests"], 1)
        self.assertEqual(usage["totals"]["total_tokens"], 150)
        self.assertAlmostEqual(usage["totals"]["reported_cost_usd"], 0.0025)
        self.assertEqual(usage["current_month"]["requests"], 1)
        self.assertEqual(usage["by_provider"][0]["provider"], "openrouter")

    def test_free_plan_limits_monthly_planner_requests_before_provider_call(self):
        customer = self._create_customer("ai-quota@example.com", "AI quota")
        result = {"planner": "rules_fallback", "status": "needs_clarification", "usage": {}}
        with patch.object(taskpilot, "build_ai_plan", return_value=result) as planner:
            for _ in range(20):
                taskpilot.customer_plan_task(
                    customer["workspace_id"],
                    taskpilot.TaskPlanRequest(request="Проверять новые заявки"),
                    {"id": customer["user_id"]},
                )
            with self.assertRaises(taskpilot.HTTPException) as denied:
                taskpilot.customer_plan_task(
                    customer["workspace_id"],
                    taskpilot.TaskPlanRequest(request="Ещё один запрос"),
                    {"id": customer["user_id"]},
                )
        self.assertEqual(denied.exception.status_code, 429)
        self.assertEqual(planner.call_count, 20)
        plan = taskpilot.customer_workspace_plan(
            customer["workspace_id"], {"id": customer["user_id"]}
        )
        self.assertEqual(plan["usage"]["ai_requests"], 20)
        self.assertEqual(plan["limits"]["ai_requests"], 20)

    def test_ai_usage_is_not_visible_to_other_workspace(self):
        owner = self._create_customer("ai-owner@example.com", "AI Owner")
        other = self._create_customer("ai-other@example.com", "AI Other")
        with self.assertRaises(taskpilot.HTTPException) as denied:
            taskpilot.customer_ai_usage(
                owner["workspace_id"], {"id": other["user_id"]}
            )
        self.assertEqual(denied.exception.status_code, 404)

    def test_ai_usage_is_restricted_to_workspace_admins(self):
        owner = self._create_customer("ai-owner-role@example.com", "AI Owner Role")
        from tenant_auth import register_user, create_workspace_invite, accept_workspace_invite
        with taskpilot.db() as conn:
            invite = create_workspace_invite(
                conn, owner["workspace_id"], owner["user_id"],
                "ai-viewer@example.com", "viewer"
            )
            viewer = register_user(conn, "ai-viewer@example.com", "correct-horse-battery-123", "Viewer")
            accept_workspace_invite(conn, invite["token"], viewer["user_id"])
        with self.assertRaises(taskpilot.HTTPException) as denied:
            taskpilot.customer_ai_usage(
                owner["workspace_id"], {"id": viewer["user_id"]}
            )
        self.assertEqual(denied.exception.status_code, 403)

    def test_workspace_plan_is_private_and_defaults_to_free(self):
        first = self._create_customer("owner1@example.com", "Alpha")
        second = self._create_customer("owner2@example.com", "Beta")
        plan = taskpilot.customer_workspace_plan(first["workspace_id"], {"id": first["user_id"]})
        self.assertEqual(plan["plan_id"], "free")
        self.assertFalse(plan["billing_enabled"])
        with self.assertRaises(taskpilot.HTTPException) as denied:
            taskpilot.customer_workspace_plan(second["workspace_id"], {"id": first["user_id"]})
        self.assertEqual(denied.exception.status_code, 404)

    def test_customer_task_access_is_isolated_between_workspaces(self):
        first = self._create_customer("owner1@example.com", "Alpha")
        second = self._create_customer("owner2@example.com", "Beta")
        with self.assertRaises(taskpilot.HTTPException) as denied:
            taskpilot.customer_list_tasks(second["workspace_id"], {"id": first["user_id"]})
        self.assertEqual(denied.exception.status_code, 404)

    def test_free_plan_limits_reminder_creation(self):
        customer = self._create_customer("quota@example.com", "Quota")
        payload = taskpilot.TaskCreate(
            name="Daily reminder", task_type="telegram_reminder",
            message="Review new requests", interval_minutes=60
        )
        for _ in range(3):
            taskpilot.customer_create_task(customer["workspace_id"], payload, {"id": customer["user_id"]})
        with self.assertRaises(taskpilot.HTTPException) as denied:
            taskpilot.customer_create_task(customer["workspace_id"], payload, {"id": customer["user_id"]})
        self.assertEqual(denied.exception.status_code, 409)

    def test_free_plan_limits_workflow_creation(self):
        customer = self._create_customer("workflow-quota@example.com", "Workflow quota")
        payload = taskpilot.WorkflowCreateRequest(
            name="Test workflow",
            config={
                "trigger": {"type": "manual"},
                "conditions": [],
                "actions": [{"type": "log", "message": "Test"}],
            },
        )
        for _ in range(3):
            taskpilot.customer_workflow_create(customer["workspace_id"], payload, {"id": customer["user_id"]})
        with self.assertRaises(taskpilot.HTTPException) as denied:
            taskpilot.customer_workflow_create(customer["workspace_id"], payload, {"id": customer["user_id"]})
        self.assertEqual(denied.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
