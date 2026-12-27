import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as taskpilot


class TaskPilotMvpTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = taskpilot.DB_PATH
        taskpilot.DB_PATH = Path(self.temp_dir.name) / "test.sqlite3"
        taskpilot.init_db()

    def tearDown(self):
        taskpilot.DB_PATH = self.original_db
        self.temp_dir.cleanup()

    def test_catalog_marks_only_reminder_available(self):
        items = taskpilot.catalog()
        available = [item["id"] for item in items if item["status"] == "available"]
        self.assertEqual(available, ["telegram_reminder"])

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

    def test_unavailable_task_type_is_rejected(self):
        with self.assertRaises(ValueError):
            taskpilot.TaskCreate(
                name="Vehicle search",
                task_type="vehicle_monitor",
                message="Find cars",
                interval_minutes=60
            )


if __name__ == "__main__":
    unittest.main()
