import json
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


    def _create_active_http_workflow(self, email):
        customer = self._create_customer(email, "HTTP workflow")
        config = {
            "trigger": {"type": "manual"},
            "conditions": [],
            "actions": [{
                "type": "http_request",
                "connection_id": "connection-test",
                "path": "events",
            }],
        }
        with taskpilot.db() as conn:
            workflow = taskpilot.create_workflow(
                conn, customer["workspace_id"], customer["user_id"],
                "HTTP delivery", "", config, taskpilot.now_utc()
            )
            taskpilot.set_workflow_status(
                conn, customer["workspace_id"], workflow["id"],
                "active", taskpilot.now_utc()
            )
        return customer, workflow["id"]

    def test_uncertain_action_can_be_manually_confirmed_without_replay(self):
        customer, workflow_id = self._create_active_http_workflow("manual-recovery@example.com")
        with taskpilot.db() as conn:
            queued = taskpilot.enqueue_job(
                conn, customer["workspace_id"], workflow_id, "manual", {},
                "manual:" + workflow_id + ":manual-recovery", taskpilot.now_utc()
            )
            claimed = taskpilot.claim_jobs(conn, taskpilot.now_utc(), 1)
            taskpilot.fail_job(
                conn, queued["id"], claimed[0]["lease_token"], "TimeoutError",
                taskpilot.now_utc(), retryable=False
            )
            taskpilot.begin_action_execution(
                conn, customer["workspace_id"], queued["id"], 0,
                "a" * 64, taskpilot.now_utc()
            )
            taskpilot.mark_action_execution_uncertain(
                conn, customer["workspace_id"], queued["id"], 0, taskpilot.now_utc()
            )

        pending = taskpilot.customer_workflow_action_executions(
            customer["workspace_id"], workflow_id, {"id": customer["user_id"]}
        )
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["state"], "uncertain")
        result = taskpilot.customer_workflow_action_execution_resolve(
            customer["workspace_id"], workflow_id, queued["id"], 0,
            {"resolution": "confirmed_succeeded"},
            {"id": customer["user_id"]},
        )
        self.assertEqual(result["status"], "confirmed_succeeded")
        with taskpilot.db() as conn:
            row = conn.execute(
                """SELECT state,result_json FROM workflow_action_executions
                   WHERE workspace_id=? AND execution_id=? AND step_index=0""",
                (customer["workspace_id"], queued["id"]),
            ).fetchone()
        self.assertEqual(row["state"], "succeeded")
        self.assertTrue(json.loads(row["result_json"])["confirmed_by_operator"])
        self.assertEqual(
            taskpilot.customer_workflow_action_executions(
                customer["workspace_id"], workflow_id, {"id": customer["user_id"]}
            ), []
        )

    def test_active_job_cannot_have_external_action_manually_confirmed(self):
        customer, workflow_id = self._create_active_http_workflow("active-recovery-block@example.com")
        with taskpilot.db() as conn:
            queued = taskpilot.enqueue_job(
                conn, customer["workspace_id"], workflow_id, "manual", {},
                "active-recovery-block:" + workflow_id, taskpilot.now_utc()
            )
            taskpilot.begin_action_execution(
                conn, customer["workspace_id"], queued["id"], 0,
                "d" * 64, taskpilot.now_utc()
            )

        with self.assertRaises(taskpilot.HTTPException) as blocked:
            taskpilot.customer_workflow_action_execution_resolve(
                customer["workspace_id"], workflow_id, queued["id"], 0,
                {"resolution": "confirmed_succeeded"},
                {"id": customer["user_id"]},
            )
        self.assertEqual(blocked.exception.status_code, 409)
        with taskpilot.db() as conn:
            state = conn.execute(
                """SELECT state FROM workflow_action_executions
                   WHERE workspace_id=? AND execution_id=? AND step_index=0""",
                (customer["workspace_id"], queued["id"]),
            ).fetchone()["state"]
        self.assertEqual(state, "started")

    def test_uncertain_action_recovery_is_admin_only_and_does_not_allow_retry(self):
        customer, workflow_id = self._create_active_http_workflow("manual-recovery-role@example.com")
        with taskpilot.db() as conn:
            queued = taskpilot.enqueue_job(
                conn, customer["workspace_id"], workflow_id, "manual", {},
                "manual:" + workflow_id + ":manual-recovery-role", taskpilot.now_utc()
            )
            taskpilot.begin_action_execution(
                conn, customer["workspace_id"], queued["id"], 0,
                "b" * 64, taskpilot.now_utc()
            )
        from tenant_auth import create_workspace_invite, register_user, accept_workspace_invite
        with taskpilot.db() as conn:
            invite = create_workspace_invite(
                conn, customer["workspace_id"], customer["user_id"],
                "recovery-viewer@example.com", "viewer"
            )
            viewer = register_user(
                conn, "recovery-viewer@example.com",
                "correct-horse-battery-123", "Recovery viewer"
            )
            accept_workspace_invite(conn, invite["token"], viewer["user_id"])
        with self.assertRaises(taskpilot.HTTPException) as denied:
            taskpilot.customer_workflow_action_executions(
                customer["workspace_id"], workflow_id, {"id": viewer["user_id"]}
            )
        self.assertEqual(denied.exception.status_code, 403)
        with self.assertRaises(taskpilot.HTTPException) as rejected:
            taskpilot.customer_workflow_action_execution_resolve(
                customer["workspace_id"], workflow_id, queued["id"], 0,
                {"resolution": "retry"}, {"id": customer["user_id"]}
            )
        self.assertEqual(rejected.exception.status_code, 422)
        with taskpilot.db() as conn:
            state = conn.execute(
                """SELECT state FROM workflow_action_executions
                   WHERE workspace_id=? AND execution_id=? AND step_index=0""",
                (customer["workspace_id"], queued["id"]),
            ).fetchone()["state"]
        self.assertEqual(state, "started")

    def test_dispatch_reuses_successful_external_action_after_retry(self):
        customer, workflow_id = self._create_active_http_workflow("dispatch-replay@example.com")
        calls = []

        def send(workspace_id, action, payload, dry_run, idempotency_key=None):
            calls.append(idempotency_key)
            return {"type": "http_request", "status": 200, "data": {"ok": True}}

        with patch.object(taskpilot, "_execute_workspace_integration", side_effect=send):
            first = taskpilot._dispatch_registered_workflows(
                customer["workspace_id"], {}, "manual",
                only_workflow_id=workflow_id, raise_on_failure=True,
                execution_id="job-replay-1",
            )
            replay = taskpilot._dispatch_registered_workflows(
                customer["workspace_id"], {}, "manual",
                only_workflow_id=workflow_id, raise_on_failure=True,
                execution_id="job-replay-1",
            )

        self.assertEqual(first[0]["status"], "success")
        self.assertEqual(replay[0]["status"], "success")
        self.assertEqual(replay[0]["actions"][0]["status"], 200)
        self.assertEqual(calls, ["taskpilot:job-replay-1:0"])

    def test_dispatch_reuses_each_successful_step_in_multi_action_workflow(self):
        customer, workflow_id = self._create_active_http_workflow("dispatch-multi-replay@example.com")
        with taskpilot.db() as conn:
            row = conn.execute("SELECT config_json FROM workspace_workflows WHERE id=?", (workflow_id,)).fetchone()
            config = json.loads(row["config_json"])
            config["actions"].append({"type": "http_request", "connection_id": "connection-test", "path": "audit-events"})
            conn.execute("UPDATE workspace_workflows SET config_json=? WHERE id=?", (json.dumps(config), workflow_id))
            conn.commit()

        calls = []
        def send(workspace_id, action, payload, dry_run, idempotency_key=None):
            calls.append((action["path"], idempotency_key))
            return {"type": "http_request", "status": 200, "data": {"path": action["path"]}}

        with patch.object(taskpilot, "_execute_workspace_integration", side_effect=send):
            first = taskpilot._dispatch_registered_workflows(customer["workspace_id"], {}, "manual", only_workflow_id=workflow_id, raise_on_failure=True, execution_id="job-multi-replay-1")
            replay = taskpilot._dispatch_registered_workflows(customer["workspace_id"], {}, "manual", only_workflow_id=workflow_id, raise_on_failure=True, execution_id="job-multi-replay-1")

        self.assertEqual(first[0]["status"], "success")
        self.assertEqual(replay[0]["status"], "success")
        self.assertEqual([item["data"]["path"] for item in replay[0]["actions"]], ["events", "audit-events"])
        self.assertEqual(calls, [("events", "taskpilot:job-multi-replay-1:0"), ("audit-events", "taskpilot:job-multi-replay-1:1")])

    def test_dispatch_blocks_replay_of_started_action_after_process_crash(self):
        customer, workflow_id = self._create_active_http_workflow("dispatch-crash-started@example.com")
        import hashlib
        action = {"type": "http_request", "connection_id": "connection-test", "path": "events"}
        fingerprint = hashlib.sha256(json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
        with taskpilot.db() as conn:
            taskpilot.begin_action_execution(conn, customer["workspace_id"], "job-crash-started-1", 0, fingerprint, taskpilot.now_utc())

        calls = []
        with patch.object(taskpilot, "_execute_workspace_integration", side_effect=lambda *args, **kwargs: calls.append("sent")):
            with self.assertRaisesRegex(RuntimeError, "ValueError"):
                taskpilot._dispatch_registered_workflows(customer["workspace_id"], {}, "manual", only_workflow_id=workflow_id, raise_on_failure=True, execution_id="job-crash-started-1")

        self.assertEqual(calls, [])
        with taskpilot.db() as conn:
            state = conn.execute("SELECT state FROM workflow_action_executions WHERE workspace_id=? AND execution_id=? AND step_index=0", (customer["workspace_id"], "job-crash-started-1")).fetchone()["state"]
        self.assertEqual(state, "started")
    def test_dispatch_blocks_automatic_replay_after_uncertain_external_failure(self):
        customer, workflow_id = self._create_active_http_workflow("dispatch-uncertain@example.com")
        calls = []

        def fail_after_attempt(*args, **kwargs):
            calls.append("attempt")
            raise TimeoutError("provider response was lost")

        with patch.object(taskpilot, "_execute_workspace_integration", side_effect=fail_after_attempt):
            with self.assertRaisesRegex(RuntimeError, "TimeoutError"):
                taskpilot._dispatch_registered_workflows(
                    customer["workspace_id"], {}, "manual",
                    only_workflow_id=workflow_id, raise_on_failure=True,
                    execution_id="job-uncertain-1",
                )
            with self.assertRaisesRegex(RuntimeError, "ValueError"):
                taskpilot._dispatch_registered_workflows(
                    customer["workspace_id"], {}, "manual",
                    only_workflow_id=workflow_id, raise_on_failure=True,
                    execution_id="job-uncertain-1",
                )

        self.assertEqual(calls, ["attempt"])
        with taskpilot.db() as conn:
            state = conn.execute(
                """SELECT state FROM workflow_action_executions
                   WHERE workspace_id=? AND execution_id=? AND step_index=0""",
                (customer["workspace_id"], "job-uncertain-1"),
            ).fetchone()["state"]
        self.assertEqual(state, "uncertain")

    def test_dispatch_rejects_changed_action_config_for_existing_execution(self):
        customer, workflow_id = self._create_active_http_workflow("dispatch-fingerprint@example.com")
        calls = []

        def send(workspace_id, action, payload, dry_run, idempotency_key=None):
            calls.append(action["path"])
            return {"type": "http_request", "status": 200}

        with patch.object(taskpilot, "_execute_workspace_integration", side_effect=send):
            first = taskpilot._dispatch_registered_workflows(
                customer["workspace_id"], {}, "manual",
                only_workflow_id=workflow_id, raise_on_failure=True,
                execution_id="job-config-change-1",
            )
            self.assertEqual(first[0]["status"], "success")
            with taskpilot.db() as conn:
                row = conn.execute(
                    "SELECT config_json FROM workspace_workflows WHERE id=?",
                    (workflow_id,),
                ).fetchone()
                config = json.loads(row["config_json"])
                config["actions"][0]["path"] = "different-event"
                conn.execute(
                    "UPDATE workspace_workflows SET config_json=? WHERE id=?",
                    (json.dumps(config), workflow_id),
                )
                conn.commit()
            with self.assertRaisesRegex(RuntimeError, "ValueError"):
                taskpilot._dispatch_registered_workflows(
                    customer["workspace_id"], {}, "manual",
                    only_workflow_id=workflow_id, raise_on_failure=True,
                    execution_id="job-config-change-1",
                )

        self.assertEqual(calls, ["events"])



    def test_dispatch_does_not_repeat_successful_telegram_action(self):
        customer = self._create_customer("telegram-ledger@example.com", "Telegram ledger")
        config = {
            "trigger": {"type": "manual"},
            "conditions": [],
            "actions": [{"type": "telegram_message", "message": "Hello"}],
        }
        with taskpilot.db() as conn:
            workflow = taskpilot.create_workflow(
                conn, customer["workspace_id"], customer["user_id"],
                "Telegram delivery", "", config, taskpilot.now_utc()
            )
            taskpilot.set_workflow_status(
                conn, customer["workspace_id"], workflow["id"], "active", taskpilot.now_utc()
            )
            conn.execute(
                """INSERT INTO workspace_telegram_destinations
                   (workspace_id,chat_id,connected_by,connected_at) VALUES(?,?,?,?)""",
                (customer["workspace_id"], "123456", customer["user_id"], taskpilot.now_utc().isoformat()),
            )
            conn.commit()

        with patch.object(taskpilot, "telegram_send_to_chat") as send:
            first = taskpilot._dispatch_registered_workflows(
                customer["workspace_id"], {}, "manual",
                only_workflow_id=workflow["id"], raise_on_failure=True,
                execution_id="job-telegram-replay-1",
            )
            replay = taskpilot._dispatch_registered_workflows(
                customer["workspace_id"], {}, "manual",
                only_workflow_id=workflow["id"], raise_on_failure=True,
                execution_id="job-telegram-replay-1",
            )

        self.assertEqual(first[0]["status"], "success")
        self.assertEqual(replay[0]["status"], "success")
        send.assert_called_once_with("123456", "Hello")

    def test_resume_dead_job_continues_after_completed_external_step(self):
        customer, workflow_id = self._create_active_http_workflow("resume-workflow@example.com")
        with taskpilot.db() as conn:
            row = conn.execute(
                "SELECT config_json FROM workspace_workflows WHERE id=?", (workflow_id,)
            ).fetchone()
            config = json.loads(row["config_json"])
            config["actions"].append({
                "type": "http_request", "connection_id": "connection-test", "path": "audit-events"
            })
            conn.execute(
                "UPDATE workspace_workflows SET config_json=? WHERE id=?",
                (json.dumps(config), workflow_id),
            )
            queued = taskpilot.enqueue_job(
                conn, customer["workspace_id"], workflow_id, "manual", {},
                "resume:" + workflow_id, taskpilot.now_utc()
            )
            claimed = taskpilot.claim_jobs(conn, taskpilot.now_utc())
            taskpilot.fail_job(
                conn, queued["id"], claimed[0]["lease_token"], "TimeoutError",
                taskpilot.now_utc(), retryable=False
            )
            first_action = config["actions"][0]
            fingerprint = __import__("hashlib").sha256(
                json.dumps(first_action, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            taskpilot.begin_action_execution(
                conn, customer["workspace_id"], queued["id"], 0, fingerprint, taskpilot.now_utc()
            )
            taskpilot.complete_action_execution(
                conn, customer["workspace_id"], queued["id"], 0,
                {"type": "http_request", "status": 200}, taskpilot.now_utc()
            )

        resumed = taskpilot.customer_workflow_job_resume(
            customer["workspace_id"], workflow_id, queued["id"],
            {"id": customer["user_id"]}
        )
        self.assertEqual(resumed, {"status": "queued", "job_id": queued["id"]})

        with taskpilot.db() as conn:
            jobs = taskpilot.claim_jobs(conn, taskpilot.now_utc())
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], queued["id"])
        calls = []

        def send(workspace_id, action, payload, dry_run, idempotency_key=None):
            calls.append(action["path"])
            return {"type": "http_request", "status": 200}

        with patch.object(taskpilot, "_execute_workspace_integration", side_effect=send):
            result = taskpilot._dispatch_registered_workflows(
                customer["workspace_id"], {}, "manual",
                only_workflow_id=workflow_id, raise_on_failure=True,
                execution_id=queued["id"],
            )

        self.assertEqual(result[0]["status"], "success")
        self.assertEqual(calls, ["audit-events"])

    def test_resume_dead_job_requires_all_uncertain_actions_resolved(self):
        customer, workflow_id = self._create_active_http_workflow("resume-unresolved@example.com")
        with taskpilot.db() as conn:
            queued = taskpilot.enqueue_job(
                conn, customer["workspace_id"], workflow_id, "manual", {},
                "resume-unresolved:" + workflow_id, taskpilot.now_utc()
            )
            claimed = taskpilot.claim_jobs(conn, taskpilot.now_utc())
            taskpilot.fail_job(
                conn, queued["id"], claimed[0]["lease_token"], "TimeoutError",
                taskpilot.now_utc(), retryable=False
            )
            taskpilot.begin_action_execution(
                conn, customer["workspace_id"], queued["id"], 0, "c" * 64, taskpilot.now_utc()
            )
            taskpilot.mark_action_execution_uncertain(
                conn, customer["workspace_id"], queued["id"], 0, taskpilot.now_utc()
            )

        with self.assertRaises(taskpilot.HTTPException) as blocked:
            taskpilot.customer_workflow_job_resume(
                customer["workspace_id"], workflow_id, queued["id"],
                {"id": customer["user_id"]}
            )
        self.assertEqual(blocked.exception.status_code, 409)
        with taskpilot.db() as conn:
            status = conn.execute(
                "SELECT status FROM workflow_jobs WHERE id=?", (queued["id"],)
            ).fetchone()["status"]
        self.assertEqual(status, "dead")

if __name__ == "__main__":
    unittest.main()
