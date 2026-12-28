import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from durable_queue import (
    init_queue_db, enqueue_job, enqueue_due_schedules, claim_jobs,
    complete_job, fail_job, MAX_ATTEMPTS, LEASE_SECONDS,
    begin_action_execution, complete_action_execution, mark_action_execution_uncertain,
)


class DurableQueueTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE workspaces(id TEXT PRIMARY KEY);
            CREATE TABLE auth_users(id TEXT PRIMARY KEY);
            CREATE TABLE workspace_workflows(
                id TEXT PRIMARY KEY, workspace_id TEXT, config_json TEXT,
                status TEXT, trigger_type TEXT, next_run_at TEXT, updated_at TEXT
            );
            INSERT INTO workspaces VALUES ('w1');
            INSERT INTO auth_users VALUES ('u1');
            INSERT INTO workspace_workflows VALUES (
                'wf1','w1','{"trigger":{"type":"schedule","interval_minutes":15}}',
                'active','schedule','2026-12-28T00:00:00+00:00','2026-12-28T00:00:00+00:00'
            );
        """)
        init_queue_db(self.conn)
        self.now = datetime(2026, 12, 28, 0, 20, tzinfo=timezone.utc)

    def test_enqueue_is_idempotent_per_workspace_key(self):
        first = enqueue_job(self.conn, "w1", "wf1", "manual", {"x": 1}, "request:1", self.now)
        second = enqueue_job(self.conn, "w1", "wf1", "manual", {"x": 2}, "request:1", self.now)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM workflow_jobs").fetchone()[0], 1)

    def test_claim_increments_attempt_and_completes(self):
        job = enqueue_job(self.conn, "w1", "wf1", "manual", {"x": 1}, "request:2", self.now)
        claimed = claim_jobs(self.conn, self.now, 10)
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["id"], job["id"])
        self.assertEqual(claimed[0]["attempts"], 1)
        self.assertTrue(complete_job(self.conn, job["id"], claimed[0]["lease_token"], self.now))
        self.assertEqual(self.conn.execute("SELECT status FROM workflow_jobs").fetchone()[0], "succeeded")

    def test_failed_job_retries_with_backoff_then_dead_letters(self):
        job = enqueue_job(self.conn, "w1", "wf1", "manual", {}, "request:3", self.now)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            claimed = claim_jobs(self.conn, self.now + timedelta(days=attempt), 1)
            self.assertEqual(len(claimed), 1)
            outcome = fail_job(self.conn, job["id"], claimed[0]["lease_token"], "TimeoutError", self.now + timedelta(days=attempt))
        self.assertEqual(outcome["status"], "dead")
        self.assertEqual(self.conn.execute("SELECT attempts FROM workflow_jobs").fetchone()[0], MAX_ATTEMPTS)
        self.assertEqual(self.conn.execute("SELECT last_error FROM workflow_jobs").fetchone()[0], "TimeoutError")

    def test_second_worker_cannot_claim_an_unexpired_job(self):
        enqueue_job(self.conn, "w1", "wf1", "manual", {}, "request:exclusive", self.now)
        first = claim_jobs(self.conn, self.now, 1)
        second = claim_jobs(self.conn, self.now + timedelta(seconds=10), 1)
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])

    def test_permanent_error_goes_to_dead_letter_without_retry(self):
        job = enqueue_job(self.conn, "w1", "wf1", "manual", {}, "request:permanent", self.now)
        claimed = claim_jobs(self.conn, self.now, 1)
        outcome = fail_job(self.conn, job["id"], claimed[0]["lease_token"], "ValueError", self.now, retryable=False)
        self.assertEqual(outcome["status"], "dead")
        self.assertEqual(self.conn.execute("SELECT attempts FROM workflow_jobs").fetchone()[0], 1)

    def test_expired_lease_can_be_reclaimed_after_worker_crash(self):
        job = enqueue_job(self.conn, "w1", "wf1", "manual", {}, "request:4", self.now)
        first = claim_jobs(self.conn, self.now, 1)
        self.assertEqual(first[0]["id"], job["id"])
        early = claim_jobs(self.conn, self.now + timedelta(seconds=LEASE_SECONDS - 1), 1)
        self.assertEqual(early, [])
        recovered = claim_jobs(self.conn, self.now + timedelta(seconds=LEASE_SECONDS + 1), 1)
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["attempts"], 2)
        self.assertNotEqual(first[0]["lease_token"], recovered[0]["lease_token"])
        self.assertFalse(complete_job(self.conn, job["id"], first[0]["lease_token"], self.now + timedelta(seconds=LEASE_SECONDS + 2)))
        self.assertTrue(complete_job(self.conn, job["id"], recovered[0]["lease_token"], self.now + timedelta(seconds=LEASE_SECONDS + 2)))

    def test_expired_final_attempt_moves_to_dead_letter(self):
        job = enqueue_job(self.conn, "w1", "wf1", "manual", {}, "request:final-crash", self.now)
        claimed = None
        for attempt in range(MAX_ATTEMPTS):
            claimed = claim_jobs(self.conn, self.now + timedelta(days=attempt), 1)
            self.assertEqual(len(claimed), 1)
            if attempt < MAX_ATTEMPTS - 1:
                result = fail_job(self.conn, job["id"], claimed[0]["lease_token"], "TimeoutError", self.now + timedelta(days=attempt))
                self.assertEqual(result["status"], "pending")
        recovered = claim_jobs(self.conn, self.now + timedelta(days=MAX_ATTEMPTS) + timedelta(seconds=LEASE_SECONDS + 1), 1)
        self.assertEqual(recovered, [])
        row = self.conn.execute("SELECT status,last_error,finished_at FROM workflow_jobs WHERE id=?", (job["id"],)).fetchone()
        self.assertEqual(row["status"], "dead")
        self.assertEqual(row["last_error"], "WorkerLeaseExpired")
        self.assertIsNotNone(row["finished_at"])

    def test_stale_worker_cannot_fail_reclaimed_job(self):
        job = enqueue_job(self.conn, "w1", "wf1", "manual", {}, "request:stale-fail", self.now)
        first = claim_jobs(self.conn, self.now, 1)[0]
        second = claim_jobs(self.conn, self.now + timedelta(seconds=LEASE_SECONDS + 1), 1)[0]
        self.assertIsNone(fail_job(self.conn, job["id"], first["lease_token"], "TimeoutError", self.now + timedelta(seconds=LEASE_SECONDS + 2)))
        self.assertTrue(fail_job(self.conn, job["id"], second["lease_token"], "TimeoutError", self.now + timedelta(seconds=LEASE_SECONDS + 2)))

    def test_due_schedule_and_queue_insert_are_atomic_and_deduped(self):
        inserted = enqueue_due_schedules(self.conn, self.now, 10)
        self.assertEqual(inserted, 1)
        self.assertEqual(enqueue_due_schedules(self.conn, self.now, 10), 0)
        row = self.conn.execute("SELECT next_run_at FROM workspace_workflows WHERE id='wf1'").fetchone()
        self.assertEqual(row["next_run_at"], (self.now + timedelta(minutes=15)).isoformat())
        job = self.conn.execute("SELECT * FROM workflow_jobs").fetchone()
        self.assertEqual(job["trigger_type"], "schedule")
        self.assertEqual(json.loads(job["payload_json"]), {})

    def test_external_action_result_is_reused_after_job_retry(self):
        first = begin_action_execution(self.conn, "w1", "job-1", 0, "a" * 64, self.now)
        self.assertEqual(first["state"], "new")
        self.assertTrue(complete_action_execution(
            self.conn, "w1", "job-1", 0, {"type": "http_request", "status": 200}, self.now
        ))
        replay = begin_action_execution(self.conn, "w1", "job-1", 0, "a" * 64, self.now)
        self.assertEqual(replay["state"], "succeeded")
        self.assertEqual(replay["result"]["status"], 200)

    def test_uncertain_external_action_is_never_replayed_automatically(self):
        first = begin_action_execution(self.conn, "w1", "job-2", 1, "b" * 64, self.now)
        self.assertEqual(first["state"], "new")
        self.assertTrue(mark_action_execution_uncertain(
            self.conn, "w1", "job-2", 1, self.now
        ))
        replay = begin_action_execution(self.conn, "w1", "job-2", 1, "b" * 64, self.now)
        self.assertEqual(replay["state"], "uncertain")

    def test_action_config_change_conflicts_with_saved_execution(self):
        first = begin_action_execution(self.conn, "w1", "job-config", 0, "a" * 64, self.now)
        self.assertEqual(first["state"], "new")
        self.assertTrue(complete_action_execution(
            self.conn, "w1", "job-config", 0, {"type": "http_request", "status": 200}, self.now
        ))
        changed = begin_action_execution(self.conn, "w1", "job-config", 0, "c" * 64, self.now)
        self.assertEqual(changed["state"], "conflict")
        self.assertIsNone(changed.get("result"))

    def test_payload_limit_and_unknown_trigger_are_rejected(self):
        with self.assertRaises(ValueError):
            enqueue_job(self.conn, "w1", "wf1", "python", {}, "bad", self.now)
        with self.assertRaises(ValueError):
            enqueue_job(self.conn, "w1", "wf1", "manual", {"large": "x" * 17000}, "large", self.now)


if __name__ == "__main__":
    unittest.main()
