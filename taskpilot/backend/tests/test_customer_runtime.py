import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from tenant_auth import init_auth_db, register_user
from customer_runtime import (
    init_customer_runtime_db, create_pairing_code, consume_pairing_code,
    telegram_connection_status, set_task_enabled, task_runtime_state,
    claim_due_tasks, finish_task_run, list_task_runs,
)


class CustomerRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        init_auth_db(self.conn)
        self.owner = register_user(
            self.conn, "owner@example.com", "a-very-long-password-123", "Alpha"
        )
        self.workspace_id = self.owner["workspace_id"]
        self.now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        self.conn.execute("""
            CREATE TABLE workspace_tasks (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
                created_by TEXT NOT NULL REFERENCES auth_users(id),
                name TEXT NOT NULL,
                task_type TEXT NOT NULL,
                message TEXT NOT NULL,
                interval_minutes INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'configured'
                    CHECK(status IN ('configured','paused')),
                created_at TEXT NOT NULL
            )
        """)
        self.conn.execute("""
            INSERT INTO workspace_tasks
            (id,workspace_id,created_by,name,task_type,message,interval_minutes,status,created_at)
            VALUES('task-1',?,?,?,?,?,15,'configured',?)
        """, (
            self.workspace_id, self.owner["user_id"], "Reminder",
            "telegram_reminder", "Check the queue", self.now.isoformat()
        ))
        init_customer_runtime_db(self.conn)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_pairing_code_is_single_use_and_binds_workspace_chat(self):
        pairing = create_pairing_code(
            self.conn, self.workspace_id, self.owner["user_id"], self.now
        )
        result = consume_pairing_code(
            self.conn, pairing["code"].lower(), 123456, self.now
        )
        self.assertEqual(result["workspace_id"], self.workspace_id)
        self.assertTrue(telegram_connection_status(self.conn, self.workspace_id)["connected"])
        with self.assertRaises(ValueError):
            consume_pairing_code(
                self.conn, pairing["code"], 123456, self.now
            )

    def test_new_pairing_code_invalidates_previous_code(self):
        first = create_pairing_code(
            self.conn, self.workspace_id, self.owner["user_id"], self.now
        )
        second = create_pairing_code(
            self.conn, self.workspace_id, self.owner["user_id"], self.now
        )
        self.assertEqual(len(second["code"]), 16)
        with self.assertRaises(ValueError):
            consume_pairing_code(self.conn, first["code"], 123456, self.now)
        consume_pairing_code(self.conn, second["code"], 123456, self.now)

    def test_expired_pairing_code_is_rejected(self):
        pairing = create_pairing_code(
            self.conn, self.workspace_id, self.owner["user_id"], self.now
        )
        with self.assertRaises(ValueError):
            consume_pairing_code(
                self.conn, pairing["code"], 123456,
                self.now + timedelta(minutes=11)
            )

    def test_pairing_rejects_group_chat_ids(self):
        pairing = create_pairing_code(
            self.conn, self.workspace_id, self.owner["user_id"], self.now
        )
        with self.assertRaises(ValueError):
            consume_pairing_code(
                self.conn, pairing["code"], -123456, self.now
            )

    def test_due_task_is_claimed_only_after_telegram_connected(self):
        set_task_enabled(
            self.conn, self.workspace_id, "task-1", True, self.now, 15
        )
        self.assertEqual(claim_due_tasks(self.conn, self.now + timedelta(minutes=16)), [])
        pairing = create_pairing_code(
            self.conn, self.workspace_id, self.owner["user_id"], self.now
        )
        consume_pairing_code(
            self.conn, pairing["code"], 123456, self.now
        )
        claimed = claim_due_tasks(self.conn, self.now + timedelta(minutes=16))
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["chat_id"], "123456")
        self.assertEqual(claim_due_tasks(self.conn, self.now + timedelta(minutes=16)), [])

    def test_successful_run_is_recorded_and_resets_failures(self):
        pairing = create_pairing_code(
            self.conn, self.workspace_id, self.owner["user_id"], self.now
        )
        consume_pairing_code(
            self.conn, pairing["code"], 123456, self.now
        )
        set_task_enabled(
            self.conn, self.workspace_id, "task-1", True, self.now, 15
        )
        claimed = claim_due_tasks(self.conn, self.now + timedelta(minutes=16))[0]
        finish_task_run(
            self.conn, claimed["run_id"], "task-1", True,
            self.now + timedelta(minutes=16)
        )
        runs = list_task_runs(self.conn, self.workspace_id, "task-1")
        self.assertEqual(runs[0]["status"], "success")
        self.assertEqual(task_runtime_state(self.conn, self.workspace_id, "task-1")["failure_count"], 0)

    def test_three_delivery_failures_disable_task(self):
        pairing = create_pairing_code(
            self.conn, self.workspace_id, self.owner["user_id"], self.now
        )
        consume_pairing_code(
            self.conn, pairing["code"], 123456, self.now
        )
        set_task_enabled(
            self.conn, self.workspace_id, "task-1", True, self.now, 15
        )
        for index in range(3):
            run_time = self.now + timedelta(minutes=16 + index * 30)
            claimed = claim_due_tasks(self.conn, run_time)
            self.assertEqual(len(claimed), 1)
            finish_task_run(
                self.conn, claimed[0]["run_id"], "task-1", False,
                run_time, "TimeoutError"
            )
        state = task_runtime_state(self.conn, self.workspace_id, "task-1")
        self.assertFalse(state["execution_enabled"])
        self.assertEqual(state["failure_count"], 3)
        self.assertEqual(len(list_task_runs(self.conn, self.workspace_id, "task-1")), 3)


if __name__ == "__main__":
    unittest.main()
