import json
import sqlite3
import unittest
from datetime import datetime, timezone
from workflow_engine import (
    init_workflow_db, validate_workflow, condition_matches, render_message,
    create_workflow, update_workflow, get_workflow, set_workflow_status, record_run, finish_run, list_runs, claim_due_workflows
)


class WorkflowEngineTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("""
            CREATE TABLE workspaces(id TEXT PRIMARY KEY);
            CREATE TABLE auth_users(id TEXT PRIMARY KEY);
            INSERT INTO workspaces VALUES ('w1');
            INSERT INTO auth_users VALUES ('u1');
        """)
        init_workflow_db(self.conn)
        self.now = datetime.now(timezone.utc)
        self.config = {
            "trigger": {"type": "webhook"},
            "conditions": [{"path": "lead.score", "op": "gte", "value": 50}],
            "actions": [{"type": "telegram_message", "message": "Заявка {{lead.name}}, оценка {{lead.score}}"}]
        }

    def test_create_and_workspace_scope(self):
        item = create_workflow(self.conn, "w1", "u1", "Новая заявка", "", self.config, self.now)
        self.assertEqual(item["status"], "draft")
        self.assertEqual(item["config"]["trigger"]["type"], "webhook")
        self.assertIsNone(get_workflow(self.conn, "other", item["id"]))

    def test_update_workflow_versioning_and_validation(self):
        item = create_workflow(self.conn, "w1", "u1", "Сценарий", "", self.config, self.now)
        updated_config = {
            "trigger": {"type": "manual"}, "conditions": [],
            "actions": [
                {"type": "log", "message": "Первый шаг"},
                {"type": "telegram_message", "message": "Второй шаг {{lead.name}}"},
            ],
        }
        updated = update_workflow(
            self.conn, "w1", item["id"], "Обновлённый сценарий", "Описание",
            updated_config, 1, self.now
        )
        self.assertEqual(updated["version"], 2)
        self.assertEqual(len(updated["config"]["actions"]), 2)
        self.assertEqual(updated["trigger_type"], "manual")
        with self.assertRaises(RuntimeError):
            update_workflow(self.conn, "w1", item["id"], "Устаревшая правка", "",
                            self.config, 1, self.now)
        self.assertIsNone(update_workflow(self.conn, "other", item["id"], "Чужой", "",
                                          self.config, 2, self.now))

    def test_active_workflow_must_be_paused_before_edit(self):
        item = create_workflow(self.conn, "w1", "u1", "Активный", "", self.config, self.now)
        set_workflow_status(self.conn, "w1", item["id"], "active", self.now)
        with self.assertRaises(ValueError):
            update_workflow(self.conn, "w1", item["id"], "Нельзя менять", "",
                            self.config, 1, self.now)

    def test_rejects_unknown_action_and_code_fields(self):
        with self.assertRaises(ValueError):
            validate_workflow("Test", {"trigger":{"type":"webhook"},"conditions":[],
                "actions":[{"type":"python","message":"print(1)"}]})
        with self.assertRaises(ValueError):
            validate_workflow("Test", {**self.config, "execute":"arbitrary"})

    def test_condition_operators(self):
        payload = {"lead":{"score":72,"status":"new","tags":["vip"]}}
        self.assertTrue(condition_matches(payload, [{"path":"lead.score","op":"gte","value":70}]))
        self.assertTrue(condition_matches(payload, [{"path":"lead.status","op":"eq","value":"new"}]))
        self.assertTrue(condition_matches(payload, [{"path":"lead.tags","op":"contains","value":"vip"}]))
        self.assertFalse(condition_matches(payload, [{"path":"lead.phone","op":"exists"}]))
        self.assertFalse(condition_matches(payload, [{"path":"lead.score","op":"gt","value":"bad"}]))

    def test_condition_modes_and_extended_operators(self):
        payload = {"lead": {"status": "new", "name": "Alex", "tags": ["vip"], "email": ""}}
        conditions = [
            {"path": "lead.status", "op": "eq", "value": "qualified"},
            {"path": "lead.tags", "op": "contains", "value": "vip"},
        ]
        self.assertFalse(condition_matches(payload, conditions, "all"))
        self.assertTrue(condition_matches(payload, conditions, "any"))
        self.assertTrue(condition_matches(payload, [{"path": "lead.name", "op": "starts_with", "value": "Al"}]))
        self.assertTrue(condition_matches(payload, [{"path": "lead.name", "op": "ends_with", "value": "ex"}]))
        self.assertTrue(condition_matches(payload, [{"path": "lead.status", "op": "in", "value": ["new", "open"]}]))
        self.assertTrue(condition_matches(payload, [{"path": "lead.tags", "op": "not_contains", "value": "blocked"}]))
        self.assertTrue(condition_matches(payload, [{"path": "lead.email", "op": "is_empty"}]))
        self.assertTrue(condition_matches(payload, [{"path": "lead.name", "op": "not_empty"}]))
        self.assertTrue(condition_matches(payload, [], "any"))

    def test_condition_mode_validation(self):
        with self.assertRaises(ValueError):
            validate_workflow("Проверка", {**self.config, "condition_mode": "xor"})
        with self.assertRaises(ValueError):
            validate_workflow("Проверка", {**self.config, "condition_mode": []})
        with self.assertRaises(ValueError):
            validate_workflow("Проверка", {
                "trigger": {"type": "manual"}, "conditions": [
                    {"path": "lead.status", "op": "in", "value": "new"}
                ], "actions": [{"type": "log", "message": "ok"}]
            })

    def test_safe_template(self):
        self.assertEqual(render_message("Привет {{lead.name}} {{missing}}", {"lead":{"name":"Анна"}}),
                         "Привет Анна ")

    def test_schedule_trigger_is_claimed_once(self):
        scheduled = {
            "trigger": {"type": "schedule", "interval_minutes": 15},
            "conditions": [],
            "actions": [{"type": "log", "message": "scheduled"}]
        }
        item = create_workflow(self.conn, "w1", "u1", "Периодический отчёт", "", scheduled, self.now)
        self.assertTrue(set_workflow_status(self.conn, "w1", item["id"], "active", self.now))
        self.assertEqual(claim_due_workflows(self.conn, self.now, limit=10), [])
        from datetime import timedelta
        due = claim_due_workflows(self.conn, self.now + timedelta(minutes=16), limit=10)
        self.assertEqual(due, [{"workflow_id": item["id"], "workspace_id": "w1"}])
        self.assertEqual(claim_due_workflows(self.conn, self.now + timedelta(minutes=17), limit=10), [])

    def test_rejects_malformed_registry_types_and_unknown_schedule_fields(self):
        with self.assertRaises(ValueError):
            validate_workflow("Проверка", {"trigger": {"type": {}}, "conditions": [],
                "actions": [{"type": "log", "message": "x"}]})
        with self.assertRaises(ValueError):
            validate_workflow("Проверка", {"trigger": {"type": "schedule", "interval_minutes": 60, "command": "x"},
                "conditions": [], "actions": [{"type": "log", "message": "x"}]})
        with self.assertRaises(ValueError):
            validate_workflow("Проверка", {"trigger": {"type": "manual"}, "conditions": [],
                "actions": [{"type": {}, "message": "x"}]})

    def test_schedule_interval_bounds(self):
        bad = {"trigger": {"type": "schedule", "interval_minutes": 5}, "conditions": [],
               "actions": [{"type": "log", "message": "x"}]}
        with self.assertRaises(ValueError):
            validate_workflow("Проверка", bad)

    def test_activate_and_run_history(self):
        item = create_workflow(self.conn, "w1", "u1", "Новая заявка", "", self.config, self.now)
        self.assertTrue(set_workflow_status(self.conn, "w1", item["id"], "active", self.now))
        run_id = record_run(self.conn, "w1", item["id"], "webhook", {"x":1}, self.now)
        finish_run(self.conn, run_id, "success", [{"type":"log","status":"ok"}], None, self.now)
        history = list_runs(self.conn, "w1", item["id"])
        self.assertEqual(history[0]["status"], "success")
        self.assertEqual(history[0]["result"][0]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
