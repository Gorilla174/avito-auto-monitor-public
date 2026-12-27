import sqlite3
import unittest

from tenant_auth import (
    init_auth_db,
    register_user,
    login_user,
    get_session_user,
    revoke_session,
    list_user_workspaces,
    create_workspace,
)


class TenantAuthTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        init_auth_db(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_registration_creates_owner_workspace_and_session(self):
        result = register_user(
            self.conn, "Owner@example.com", "a-very-long-password-123", "My Company"
        )
        self.assertEqual(result["email"], "owner@example.com")
        self.assertEqual(result["role"], "owner")
        user = get_session_user(self.conn, result["access_token"])
        self.assertEqual(user["id"], result["user_id"])
        workspaces = list_user_workspaces(self.conn, result["user_id"])
        self.assertEqual(len(workspaces), 1)
        self.assertEqual(workspaces[0]["name"], "My Company")
        self.assertEqual(workspaces[0]["role"], "owner")

    def test_login_issues_a_separate_session(self):
        register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        result = login_user(self.conn, "A@example.com", "correct-horse-battery-1")
        self.assertEqual(get_session_user(self.conn, result["access_token"])["email"], "a@example.com")

    def test_invalid_password_is_rejected(self):
        register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        with self.assertRaises(ValueError):
            login_user(self.conn, "a@example.com", "incorrect-password")

    def test_login_is_temporarily_blocked_after_five_failed_attempts(self):
        register_user(self.conn, "locked@example.com", "correct-horse-battery-1", "Locked")
        for _ in range(5):
            with self.assertRaises(ValueError) as failed:
                login_user(self.conn, "locked@example.com", "wrong-password")
            self.assertEqual(str(failed.exception), "Неверный email или пароль.")
        with self.assertRaises(ValueError) as blocked:
            login_user(self.conn, "locked@example.com", "correct-horse-battery-1")
        self.assertIn("Слишком много", str(blocked.exception))

    def test_duplicate_email_is_rejected_case_insensitively(self):
        register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        with self.assertRaises(ValueError):
            register_user(self.conn, "A@example.com", "another-long-password-123", "Beta")

    def test_session_can_be_revoked(self):
        result = register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        self.assertIsNotNone(get_session_user(self.conn, result["access_token"]))
        revoke_session(self.conn, result["access_token"])
        self.assertIsNone(get_session_user(self.conn, result["access_token"]))

    def test_workspace_membership_is_scoped_to_its_owner(self):
        first = register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        second = register_user(self.conn, "b@example.com", "correct-horse-battery-2", "Beta")
        create_workspace(self.conn, first["user_id"], "Alpha Branch")
        first_ids = {item["id"] for item in list_user_workspaces(self.conn, first["user_id"])}
        second_ids = {item["id"] for item in list_user_workspaces(self.conn, second["user_id"])}
        self.assertEqual(len(first_ids), 2)
        self.assertEqual(len(second_ids), 1)
        self.assertTrue(first_ids.isdisjoint(second_ids))

    def test_invite_is_single_use_and_email_bound(self):
        from tenant_auth import create_workspace_invite, accept_workspace_invite
        owner = register_user(self.conn, "owner@example.com", "correct-horse-battery-1", "Alpha")
        invited = register_user(self.conn, "worker@example.com", "correct-horse-battery-2", "Worker space")
        invite = create_workspace_invite(
            self.conn, owner["workspace_id"], owner["user_id"], "worker@example.com", "member"
        )
        accepted = accept_workspace_invite(self.conn, invite["token"], invited["user_id"])
        self.assertEqual(accepted["workspace_id"], owner["workspace_id"])
        self.assertEqual(
            [w["role"] for w in list_user_workspaces(self.conn, invited["user_id"])].count("member"), 1
        )
        with self.assertRaises(ValueError):
            accept_workspace_invite(self.conn, invite["token"], invited["user_id"])

    def test_invite_cannot_be_accepted_by_another_email(self):
        from tenant_auth import create_workspace_invite, accept_workspace_invite
        owner = register_user(self.conn, "owner@example.com", "correct-horse-battery-1", "Alpha")
        other = register_user(self.conn, "other@example.com", "correct-horse-battery-2", "Beta")
        invite = create_workspace_invite(
            self.conn, owner["workspace_id"], owner["user_id"], "expected@example.com", "viewer"
        )
        with self.assertRaises(ValueError):
            accept_workspace_invite(self.conn, invite["token"], other["user_id"])

    def test_admin_cannot_promote_another_member_to_admin(self):
        from tenant_auth import create_workspace_invite
        owner = register_user(self.conn, "owner@example.com", "correct-horse-battery-1", "Alpha")
        admin = register_user(self.conn, "admin@example.com", "correct-horse-battery-2", "Beta")
        self.conn.execute(
            "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)",
            (owner["workspace_id"], admin["user_id"], "admin", "2026-01-01T00:00:00+00:00")
        )
        self.conn.commit()
        with self.assertRaises(PermissionError):
            create_workspace_invite(
                self.conn, owner["workspace_id"], admin["user_id"], "new@example.com", "admin"
            )

    def test_only_owner_can_change_roles_or_remove_members(self):
        from tenant_auth import change_workspace_member_role, remove_workspace_member
        owner = register_user(self.conn, "owner@example.com", "correct-horse-battery-1", "Alpha")
        worker = register_user(self.conn, "worker@example.com", "correct-horse-battery-2", "Beta")
        self.conn.execute(
            "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)",
            (owner["workspace_id"], worker["user_id"], "member", "2026-01-01T00:00:00+00:00")
        )
        self.conn.commit()
        with self.assertRaises(PermissionError):
            change_workspace_member_role(
                self.conn, owner["workspace_id"], worker["user_id"], owner["user_id"], "viewer"
            )
        change_workspace_member_role(
            self.conn, owner["workspace_id"], owner["user_id"], worker["user_id"], "viewer"
        )
        self.assertEqual(
            next(w for w in list_user_workspaces(self.conn, worker["user_id"])
                 if w["id"] == owner["workspace_id"])["role"], "viewer"
        )
        remove_workspace_member(self.conn, owner["workspace_id"], owner["user_id"], worker["user_id"])
        self.assertNotIn(owner["workspace_id"], {w["id"] for w in list_user_workspaces(self.conn, worker["user_id"])})

    def test_customer_tasks_are_isolated_between_workspaces(self):
        import app as taskpilot
        from fastapi import HTTPException
        from pathlib import Path
        import tempfile

        original_db = taskpilot.DB_PATH
        with tempfile.TemporaryDirectory() as temp_dir:
            taskpilot.DB_PATH = Path(temp_dir) / "tenant-tasks.sqlite3"
            taskpilot.init_db()
            with taskpilot.db() as conn:
                first = register_user(conn, "first@example.com", "correct-horse-battery-1", "Alpha")
                second = register_user(conn, "second@example.com", "correct-horse-battery-2", "Beta")
            alpha_id = first["workspace_id"]
            beta_id = second["workspace_id"]
            payload = taskpilot.TaskCreate(
                name="Alpha reminder", message="Private text", interval_minutes=60
            )
            created = taskpilot.customer_create_task(alpha_id, payload, {"id": first["user_id"]})
            self.assertEqual(created["workspace_id"], alpha_id)
            self.assertEqual(taskpilot.customer_list_tasks(alpha_id, {"id": first["user_id"]})[0]["id"], created["id"])
            self.assertEqual(taskpilot.customer_list_tasks(beta_id, {"id": second["user_id"]}), [])
            with self.assertRaises(HTTPException) as denied:
                taskpilot.customer_update_task(beta_id, created["id"], "paused", {"id": second["user_id"]})
            self.assertEqual(denied.exception.status_code, 404)
            with self.assertRaises(HTTPException) as denied_delete:
                taskpilot.customer_delete_task(beta_id, created["id"], {"id": second["user_id"]})
            self.assertEqual(denied_delete.exception.status_code, 404)
            self.assertEqual(len(taskpilot.customer_list_tasks(alpha_id, {"id": first["user_id"]})), 1)
            taskpilot.DB_PATH = original_db

    def test_customer_task_roles_enforce_read_only_viewer(self):
        import app as taskpilot
        from fastapi import HTTPException
        from pathlib import Path
        import tempfile

        original_db = taskpilot.DB_PATH
        with tempfile.TemporaryDirectory() as temp_dir:
            taskpilot.DB_PATH = Path(temp_dir) / "viewer-tasks.sqlite3"
            taskpilot.init_db()
            with taskpilot.db() as conn:
                owner = register_user(conn, "owner@example.com", "correct-horse-battery-1", "Alpha")
                viewer = register_user(conn, "viewer@example.com", "correct-horse-battery-2", "Beta")
                conn.execute(
                    "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)",
                    (owner["workspace_id"], viewer["user_id"], "viewer", "2026-01-01T00:00:00+00:00")
                )
                conn.commit()
            payload = taskpilot.TaskCreate(name="Viewer attempt", message="No", interval_minutes=60)
            with self.assertRaises(HTTPException) as denied:
                taskpilot.customer_create_task(owner["workspace_id"], payload, {"id": viewer["user_id"]})
            self.assertEqual(denied.exception.status_code, 403)
            taskpilot.DB_PATH = original_db


if __name__ == "__main__":
    unittest.main()
