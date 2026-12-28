import json
import sqlite3
import unittest

from tenant_auth import init_auth_db, register_user
from audit_log import init_audit_db, write_audit_event, list_audit_events


class AuditLogTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        init_auth_db(self.conn)
        self.user = register_user(self.conn, "audit@example.com", "a-long-password-12345", "Audit")
        init_audit_db(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_metadata_only_and_sensitive_fields_are_dropped(self):
        workspace = self.user["workspace_id"]
        write_audit_event(
            self.conn, workspace, self.user["user_id"], "connection.created",
            "connection", "conn-1",
            {"provider": "smtp", "name": "Mail", "password": "do-not-store",
             "token": "secret", "payload": "{private}"},
        )
        events = list_audit_events(self.conn, workspace)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["details"], {"provider": "smtp", "name": "Mail"})
        self.assertNotIn("do-not-store", json.dumps(events))
        self.assertNotIn("secret", json.dumps(events))

    def test_limit_is_bounded_and_workspace_scoped(self):
        workspace = self.user["workspace_id"]
        for i in range(5):
            write_audit_event(self.conn, workspace, self.user["user_id"],
                              "workflow.created", "workflow", str(i))
        self.assertEqual(len(list_audit_events(self.conn, workspace, 2)), 2)
        self.assertEqual(list_audit_events(self.conn, "another-workspace"), [])


if __name__ == "__main__":
    unittest.main()
