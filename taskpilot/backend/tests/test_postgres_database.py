import unittest
from unittest.mock import patch

from postgres_database import (
    PostgreSQLConfigurationError,
    configured_database_url,
    check_postgres_connection,
    connect_postgres,
    translate_sql,
    HybridRow,
)


class PostgreSQLConfigurationTests(unittest.TestCase):
    def test_missing_database_url_keeps_postgres_optional(self):
        self.assertIsNone(configured_database_url({}))

    def test_accepts_private_postgresql_url(self):
        url = "postgresql://postgres:secret@db.internal:5432/taskpilot"
        self.assertEqual(configured_database_url({"DATABASE_URL": url}), url)

    def test_rejects_non_postgresql_url(self):
        with self.assertRaises(PostgreSQLConfigurationError):
            configured_database_url({"DATABASE_URL": "https://example.com/db"})

    def test_rejects_missing_database_name(self):
        with self.assertRaises(PostgreSQLConfigurationError):
            configured_database_url({"DATABASE_URL": "postgresql://db.internal:5432/"})

    def test_rejects_invalid_port(self):
        with self.assertRaises(PostgreSQLConfigurationError):
            configured_database_url({"DATABASE_URL": "postgresql://db.internal:99999/taskpilot"})

    @patch("postgres_database.psycopg.connect")
    def test_connect_uses_safe_timeouts_and_row_factory(self, connect):
        connect_postgres("postgresql://postgres:secret@db.internal:5432/taskpilot")
        kwargs = connect.call_args.kwargs
        self.assertEqual(kwargs["application_name"], "taskpilot")
        self.assertEqual(kwargs["connect_timeout"], 8)
        self.assertTrue(callable(kwargs["row_factory"]))

    @patch("postgres_database.connect_postgres")
    def test_connection_check_runs_read_only_select(self, connect):
        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (1,)
        self.assertTrue(check_postgres_connection("postgresql://postgres:secret@db.internal:5432/taskpilot"))
        cursor.execute.assert_called_once_with("SELECT 1")


class PostgreSQLTranslationTests(unittest.TestCase):
    def test_qmark_placeholders(self):
        self.assertEqual(translate_sql("SELECT * FROM users WHERE id=?"), "SELECT * FROM users WHERE id=%s")

    def test_qmark_inside_string_literal_is_preserved(self):
        self.assertEqual(
            translate_sql("SELECT '?' AS marker FROM users WHERE id=?"),
            "SELECT '?' AS marker FROM users WHERE id=%s",
        )

    def test_qmark_inside_quoted_identifier_is_preserved(self):
        self.assertEqual(
            translate_sql('SELECT "?" FROM users WHERE id=?'),
            'SELECT "?" FROM users WHERE id=%s',
        )

    def test_qmark_inside_sql_comments_is_preserved(self):
        self.assertEqual(
            translate_sql("SELECT id FROM users -- ? is only a comment\nWHERE id=?"),
            "SELECT id FROM users -- ? is only a comment\nWHERE id=%s",
        )

    def test_escaped_quote_does_not_end_string_literal(self):
        self.assertEqual(
            translate_sql("SELECT 'it''s ?' AS note WHERE id=?"),
            "SELECT 'it''s ?' AS note WHERE id=%s",
        )

    def test_nocase_comparison(self):
        self.assertIn("LOWER(email)=LOWER(%s)", translate_sql("SELECT * FROM users WHERE email=? COLLATE NOCASE"))

    def test_begin_immediate_is_serialized(self):
        self.assertIn("pg_advisory_xact_lock", translate_sql("BEGIN IMMEDIATE"))

    def test_pragma_foreign_keys_is_ignored(self):
        self.assertIsNone(translate_sql("PRAGMA foreign_keys = ON"))

    def test_pragma_table_info_is_supported(self):
        query = translate_sql("PRAGMA table_info(auth_users)")
        self.assertIn("information_schema.columns", query)
        self.assertIn("auth_users", query)

    def test_rowid_ordering_is_removed(self):
        self.assertIn("e.created_at DESC", translate_sql("SELECT * FROM events e ORDER BY e.rowid DESC"))

    def test_hybrid_row_supports_mapping_and_integer_access(self):
        row = HybridRow(["id", "email"], ("u1", "a@example.com"))
        self.assertEqual(row["id"], "u1")
        self.assertEqual(row[0], "u1")
        self.assertEqual(row[1], "a@example.com")


if __name__ == "__main__":
    unittest.main()
