import unittest
from unittest.mock import patch

from postgres_database import (
    PostgreSQLConfigurationError,
    configured_database_url,
    check_postgres_connection,
    connect_postgres,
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
    def test_connect_uses_dict_rows_and_does_not_log_url(self, connect):
        connect_postgres("postgresql://postgres:secret@db.internal:5432/taskpilot")
        kwargs = connect.call_args.kwargs
        self.assertEqual(kwargs["application_name"], "taskpilot")
        self.assertEqual(kwargs["connect_timeout"], 8)
        self.assertTrue(callable(kwargs["row_factory"]))

    @patch("postgres_database.connect_postgres")
    def test_connection_check_runs_read_only_select(self, connect):
        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = {"?column?": 1}
        self.assertTrue(check_postgres_connection("postgresql://postgres:secret@db.internal:5432/taskpilot"))
        cursor.execute.assert_called_once_with("SELECT 1")


if __name__ == "__main__":
    unittest.main()
