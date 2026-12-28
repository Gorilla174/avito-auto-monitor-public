import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from fastapi import HTTPException

import app as taskpilot
from tenant_auth import register_user


class CustomerExecutionApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = taskpilot.DB_PATH
        self.original_token = taskpilot.TELEGRAM_TOKEN
        taskpilot.TELEGRAM_TOKEN = "test-token"
        taskpilot.DB_PATH = Path(self.temp_dir.name) / "customer-api.sqlite3"
        taskpilot.init_db()
        with taskpilot.db() as conn:
            self.owner = register_user(
                conn, "owner@example.com", "a-very-long-password-123", "Alpha"
            )
            self.other = register_user(
                conn, "other@example.com", "another-long-password-456", "Beta"
            )
        self.workspace_id = self.owner["workspace_id"]
        self.user = {"id": self.owner["user_id"]}
        self.task = taskpilot.customer_create_task(
            self.workspace_id,
            taskpilot.TaskCreate(
                name="Daily check", message="Check the inbox", interval_minutes=15
            ),
            self.user,
        )

    def tearDown(self):
        taskpilot.DB_PATH = self.original_db
        taskpilot.TELEGRAM_TOKEN = self.original_token
        self.temp_dir.cleanup()


    def _create_external_workflow(self):
        return taskpilot.customer_workflow_create(
            self.workspace_id,
            taskpilot.WorkflowCreateRequest(
                name="Notify by email",
                description="Integration execution test",
                config={
                    "trigger": {"type": "manual"},
                    "conditions": [],
                    "actions": [{
                        "type": "email_send",
                        "connection_id": "workspace-smtp-connection",
                        "recipients": "client@example.com",
                        "subject": "New lead {{lead.name}}",
                        "body": "Hello {{lead.name}}",
                    }],
                },
            ),
            self.user,
        )

    def test_external_workflow_run_uses_workspace_scoped_executor_and_records_result(self):
        workflow = self._create_external_workflow()
        taskpilot.customer_workflow_status(
            self.workspace_id, workflow["id"],
            taskpilot.WorkflowStatusRequest(status="active"), self.user,
        )
        with patch.object(
            taskpilot, "execute_workspace_integration_action",
            return_value={"type": "email_send", "status": "sent", "recipients": 1},
        ) as execute:
            queued = taskpilot.customer_workflow_run(
                self.workspace_id, workflow["id"], {"lead": {"name": "Alex"}}, self.user
            )
            self.assertEqual(queued["status"], "pending")
            with taskpilot.db() as conn:
                jobs = taskpilot.claim_jobs(conn, taskpilot.now_utc(), limit=5)
            self.assertEqual(len(jobs), 1)
            outcomes = taskpilot._dispatch_registered_workflows(
                self.workspace_id, jobs[0]["payload"], "manual",
                only_workflow_id=workflow["id"], raise_on_failure=True
            )
            with taskpilot.db() as conn:
                taskpilot.complete_job(conn, jobs[0]["id"], jobs[0]["lease_token"], taskpilot.now_utc())
        self.assertEqual(outcomes[0]["status"], "success")
        execute.assert_called_once()
        args = execute.call_args
        self.assertEqual(args.args[1], self.workspace_id)
        self.assertEqual(args.args[2]["type"], "email_send")
        self.assertFalse(args.kwargs["dry_run"])
        history = taskpilot.customer_workflow_runs(self.workspace_id, workflow["id"], self.user)
        self.assertEqual(history[0]["status"], "success")
        self.assertEqual(history[0]["result"][0]["status"], "sent")

    def test_external_workflow_dry_run_never_executes_delivery(self):
        workflow = self._create_external_workflow()
        with patch.object(
            taskpilot, "execute_workspace_integration_action",
            return_value={"type": "email_send", "status": "would_send", "recipients": 1},
        ) as execute:
            result = taskpilot.customer_workflow_test(
                self.workspace_id, workflow["id"], {"lead": {"name": "Test"}}, self.user
            )
        self.assertEqual(result["status"], "test")
        execute.assert_called_once()
        self.assertTrue(execute.call_args.kwargs["dry_run"])
        history = taskpilot.customer_workflow_runs(self.workspace_id, workflow["id"], self.user)
        self.assertEqual(history, [])

    def test_external_workflow_run_cannot_cross_workspace(self):
        workflow = self._create_external_workflow()
        taskpilot.customer_workflow_status(
            self.workspace_id, workflow["id"],
            taskpilot.WorkflowStatusRequest(status="active"), self.user,
        )
        with self.assertRaises(HTTPException) as denied:
            taskpilot.customer_workflow_run(
                self.other["workspace_id"], workflow["id"], {},
                {"id": self.other["user_id"]},
            )
        self.assertEqual(denied.exception.status_code, 404)

    def test_company_must_connect_telegram_before_activation(self):
        with self.assertRaises(HTTPException) as denied:
            taskpilot.customer_activate_task(
                self.workspace_id, self.task["id"], self.user
            )
        self.assertEqual(denied.exception.status_code, 409)

    def test_pairing_activates_and_pauses_only_workspace_task(self):
        pairing = taskpilot.customer_telegram_pairing(self.workspace_id, self.user)
        connected = taskpilot.handle_customer_telegram_connect(pairing["code"], 555111)
        self.assertIn("подключён", connected)
        activated = taskpilot.customer_activate_task(
            self.workspace_id, self.task["id"], self.user
        )
        self.assertEqual(activated["status"], "active")
        rows = taskpilot.customer_list_tasks(self.workspace_id, self.user)
        self.assertTrue(rows[0]["execution_enabled"])
        self.assertEqual(rows[0]["next_run_at"], activated["next_run_at"])

        paused = taskpilot.customer_pause_task(
            self.workspace_id, self.task["id"], self.user
        )
        self.assertEqual(paused["status"], "paused")
        rows = taskpilot.customer_list_tasks(self.workspace_id, self.user)
        self.assertFalse(rows[0]["execution_enabled"])

    def test_test_send_records_run_without_activating_schedule(self):
        pairing = taskpilot.customer_telegram_pairing(self.workspace_id, self.user)
        taskpilot.handle_customer_telegram_connect(pairing["code"], 555111)
        with patch.object(taskpilot, "telegram_send_to_chat") as send:
            result = taskpilot.customer_test_task(
                self.workspace_id, self.task["id"], self.user
            )
        self.assertEqual(result["status"], "sent")
        send.assert_called_once()
        rows = taskpilot.customer_list_tasks(self.workspace_id, self.user)
        self.assertFalse(rows[0]["execution_enabled"])
        runs = taskpilot.customer_task_runs(self.workspace_id, self.task["id"], self.user)
        self.assertEqual(runs[0]["status"], "success")

    def test_pairing_code_cannot_be_reused(self):
        pairing = taskpilot.customer_telegram_pairing(self.workspace_id, self.user)
        taskpilot.handle_customer_telegram_connect(pairing["code"], 555111)
        with self.assertRaises(ValueError):
            taskpilot.handle_customer_telegram_connect(pairing["code"], 555222)

    def test_other_workspace_cannot_activate_task_or_read_runs(self):
        with self.assertRaises(HTTPException) as activate:
            taskpilot.customer_activate_task(
                self.other["workspace_id"], self.task["id"],
                {"id": self.other["user_id"]}
            )
        self.assertEqual(activate.exception.status_code, 404)
        with self.assertRaises(HTTPException) as runs:
            taskpilot.customer_task_runs(
                self.other["workspace_id"], self.task["id"],
                {"id": self.other["user_id"]}
            )
        self.assertEqual(runs.exception.status_code, 404)

    def test_viewer_cannot_create_telegram_pairing(self):
        with taskpilot.db() as conn:
            conn.execute(
                "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)",
                (self.workspace_id, self.other["user_id"], "viewer", "2026-12-28T00:00:00+00:00")
            )
            conn.commit()
        with self.assertRaises(HTTPException) as denied:
            taskpilot.customer_telegram_pairing(
                self.workspace_id, {"id": self.other["user_id"]}
            )
        self.assertEqual(denied.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
