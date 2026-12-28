import sqlite3
import unittest

from plan_entitlements import (
    QuotaExceeded, init_entitlements_db, require_capacity, reserve_ai_request, workspace_entitlements,
)


class PlanEntitlementsTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("""
            CREATE TABLE workspaces(id TEXT PRIMARY KEY);
            CREATE TABLE workspace_workflows(id TEXT, workspace_id TEXT, status TEXT);
            CREATE TABLE workspace_tasks(id TEXT, workspace_id TEXT);
            CREATE TABLE workspace_integrations(id TEXT, workspace_id TEXT);
            CREATE TABLE workspace_memberships(workspace_id TEXT, user_id TEXT);
            CREATE TABLE workspace_ai_usage (
                id TEXT PRIMARY KEY, workspace_id TEXT, user_id TEXT, provider TEXT,
                status TEXT, created_at TEXT
            );
            INSERT INTO workspaces VALUES ('w1');
            INSERT INTO workspaces VALUES ('w2');
        """)
        init_entitlements_db(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_workspace_defaults_to_free_plan(self):
        result = workspace_entitlements(self.conn, "w1")
        self.assertEqual(result["plan_id"], "free")
        self.assertFalse(result["billing_enabled"])
        self.assertEqual(result["limits"]["workflows"], 3)
        self.assertEqual(result["usage"]["workflows"], 0)

    def test_quota_is_scoped_to_workspace(self):
        self.conn.executemany(
            "INSERT INTO workspace_workflows VALUES (?,?,?)",
            [("a", "w1", "draft"), ("b", "w1", "active"), ("c", "w2", "active")],
        )
        result = workspace_entitlements(self.conn, "w1")
        self.assertEqual(result["usage"]["workflows"], 2)
        self.assertEqual(result["usage"]["active_workflows"], 1)
        self.assertEqual(workspace_entitlements(self.conn, "w2")["usage"]["workflows"], 1)

    def test_canceled_paid_plan_falls_back_to_free_limits(self):
        self.conn.execute(
            "INSERT INTO workspace_subscriptions(workspace_id,plan_id,status) VALUES ('w1','business','canceled')"
        )
        result = workspace_entitlements(self.conn, "w1")
        self.assertEqual(result["plan_id"], "free")
        self.assertEqual(result["limits"]["workflows"], 3)
        self.assertEqual(result["subscription_status"], "canceled")

    def test_capacity_allows_below_limit_and_rejects_at_limit(self):
        for index in range(3):
            self.conn.execute(
                "INSERT INTO workspace_workflows VALUES (?,?,?)",
                (str(index), "w1", "draft"),
            )
        with self.assertRaises(QuotaExceeded) as error:
            require_capacity(self.conn, "w1", "workflows")
        self.assertEqual(error.exception.limit, 3)
        self.assertEqual(error.exception.used, 3)

    def test_ai_request_reservation_counts_before_provider_execution(self):
        # A pending reservation already consumes quota, so simultaneous requests
        # cannot all pass a separate preflight check before any usage is recorded.
        for index in range(20):
            reserve_ai_request(self.conn, "w1", "user-1", f"request-{index}",
                               "2026-12-28T10:00:00+00:00")
        usage = workspace_entitlements(self.conn, "w1")
        self.assertEqual(usage["usage"]["ai_requests"], 20)
        self.assertEqual(usage["resources"]["ai_requests"]["remaining"], 0)
        with self.assertRaises(QuotaExceeded) as error:
            reserve_ai_request(self.conn, "w1", "user-1", "request-over-limit",
                               "2026-12-28T10:01:00+00:00")
        self.assertEqual(error.exception.limit, 20)
        self.assertEqual(error.exception.used, 20)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM workspace_ai_usage WHERE workspace_id='w1'"
        ).fetchone()[0], 20)

    def test_ai_quota_is_independent_per_workspace_and_plan(self):
        self.conn.execute(
            "INSERT INTO workspace_subscriptions(workspace_id,plan_id,status) VALUES ('w1','starter','active')"
        )
        self.assertEqual(workspace_entitlements(self.conn, "w1")["limits"]["ai_requests"], 200)
        self.assertEqual(workspace_entitlements(self.conn, "w2")["limits"]["ai_requests"], 20)
        self.conn.commit()
        reserve_ai_request(self.conn, "w2", "user-2", "w2-request", "2026-12-28T10:00:00+00:00")
        self.assertEqual(workspace_entitlements(self.conn, "w1")["usage"]["ai_requests"], 0)
        self.assertEqual(workspace_entitlements(self.conn, "w2")["usage"]["ai_requests"], 1)

    def test_active_workflow_limit_is_separate(self):
        self.conn.execute("INSERT INTO workspace_workflows VALUES ('a','w1','active')")
        require_capacity(self.conn, "w1", "workflows")
        with self.assertRaises(QuotaExceeded):
            require_capacity(self.conn, "w1", "active_workflows")


if __name__ == "__main__":
    unittest.main()
