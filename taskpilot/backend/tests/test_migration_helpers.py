import sqlite3
import unittest

from migrate_sqlite_to_postgres import dependency_order, digest_rows, quote_identifier


class MigrationHelperTests(unittest.TestCase):
    def test_dependency_order_places_parent_first(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE parent (id TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE child (id TEXT PRIMARY KEY, parent_id TEXT REFERENCES parent(id))")
        self.assertEqual(dependency_order(conn, ["child", "parent"]), ["parent", "child"])
        conn.close()

    def test_dependency_cycle_fails_closed(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE left_table (id TEXT PRIMARY KEY, right_id TEXT REFERENCES right_table(id))")
        conn.execute("CREATE TABLE right_table (id TEXT PRIMARY KEY, left_id TEXT REFERENCES left_table(id))")
        with self.assertRaises(RuntimeError):
            dependency_order(conn, ["left_table", "right_table"])
        conn.close()

    def test_digest_is_deterministic(self):
        rows = [("a", 1), ("b", 2)]
        self.assertEqual(digest_rows(rows), digest_rows(rows))
        self.assertNotEqual(digest_rows(rows), digest_rows(list(reversed(rows))))

    def test_identifier_validation(self):
        self.assertEqual(quote_identifier("workspace_tasks"), '"workspace_tasks"')
        with self.assertRaises(ValueError):
            quote_identifier("users; DROP TABLE users")


if __name__ == "__main__":
    unittest.main()
