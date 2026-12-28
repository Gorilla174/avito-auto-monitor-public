# TaskPilot PostgreSQL migration and zero-cost rollout

## Current safety state

- SQLite remains the default backend when `DATABASE_URL` is absent.
- PostgreSQL is opt-in. The verified one-time migration stores the private PostgreSQL URL in a mode-0600 file on the persistent volume; an explicit platform `DATABASE_URL`, if later configured, takes precedence.
- The one-time migration script refuses a non-empty PostgreSQL destination.
- The migration copies rows in foreign-key dependency order and verifies per-table row counts and SHA-256 content hashes before committing.
- Do not set `DATABASE_URL` on the live FadeHost app until the one-off migration has completed and the PostgreSQL integration CI is green.

## CI coverage

The TaskPilot workflow runs the SQLite unit suite and a disposable PostgreSQL 17 integration test. The integration test exercises repeated schema initialization, tenant registration/login, workflow creation and run history, durable queue enqueue/claim/complete, webhook authentication and event delivery, encrypted integration metadata, audit events, and free-plan entitlements.

## One-time migration on FadeHost

1. Keep the live app on SQLite. Do not set its `DATABASE_URL` yet.
2. The configured default SQLite file is `/data/storage/taskpilot.sqlite3` when FadeHost's `/data` volume is mounted. This is a code default, not proof of the file currently used by the running app. If `TASKPILOT_DB` or `TASKPILOT_DATA_DIR` is customized, use the actual configured path. Confirm the file exists and create/verify a restorable backup before migration.
3. In the app's Settings → Environment variables, add `TASKPILOT_MIGRATION_DATABASE_URL` with the private PostgreSQL connection URL. Do not enable public database access. This variable is read only by the one-off migration process; the live app continues using SQLite because `DATABASE_URL` remains unset.
4. In FadeHost Environment variables, add `TASKPILOT_MIGRATION_TOKEN` with a random secret of at least 48 characters. Generate it privately (password manager / secure random generator); do not put it in GitHub or this chat. Keep `TASKPILOT_MIGRATION_DATABASE_URL` private as already configured. Keep `DATABASE_URL` unset.
5. After the protected migration endpoint is deployed, open `https://taskpilot-ai.fadehost.app/__migration-control` in a browser. Enter the one-time token in the form and press **Начать перенос данных**. The token is sent in the POST body, never in the URL. The endpoint refuses to run unless the current app is still using SQLite and the source database is on the persistent `/data` volume.
6. The endpoint writes a durable migration marker to the persistent data volume, temporarily blocks API requests, waits for in-flight requests to finish, stops the in-process workers and Telegram/command polling, and starts the migration script in a separate child process. If FadeHost restarts during the copy, the marker keeps the app in maintenance mode so it cannot silently resume writing to SQLite. The child alone receives the PostgreSQL URL. The script creates and integrity-checks a timestamped SQLite safety copy, refuses a non-empty PostgreSQL destination, and verifies per-table row counts and SHA-256 hashes before committing.
7. After the data copy is verified, the running app securely writes the same private PostgreSQL URL to `/data/storage/.taskpilot-postgres-url` with file permissions `0600`, checks PostgreSQL connectivity, initializes the schema, and resumes the background workers. The migration page then reports that TaskPilot is running on PostgreSQL. This is the single-deploy path: do not set `DATABASE_URL` and do not perform another Redeploy.
8. If the page reports failure or an uncertain state, do not redeploy, do not retry, and do not set `DATABASE_URL`. The app stays in maintenance mode if the child may have committed. Review Activity/Logs and verify the PostgreSQL and SQLite backup state before any recovery.
9. After the page reports that the app is running, verify login, workspace isolation, workflows, queue claims, webhooks, integration connections, audit history, and AI usage. Keep the timestamped SQLite backup unchanged until PostgreSQL has been verified. An intentional rollback to that snapshot requires setting `TASKPILOT_ALLOW_SQLITE_ROLLBACK=true` in FadeHost and restarting the app once; the app removes the protected PostgreSQL URL override and resumes SQLite. This restores only the migration-time snapshot and can lose writes made to PostgreSQL after cutover, so use it only after assessing data loss and preserving the PostgreSQL data. Remove `TASKPILOT_ALLOW_SQLITE_ROLLBACK` after rollback is confirmed.

Never place the database URL in GitHub source, commits, issue comments, screenshots, or chat. Do not enable public database access.

## Free-tier architecture

The FadeHost free app slot is retained. The worker remains an in-process background thread in the single app because a second independent Worker app would require another app slot. PostgreSQL provides cross-process database locking for quota and queue claim transactions; this does not remove the need for a separate worker when the product outgrows the free single-app tier.

No payment provider, paid plan, paid app slot, or paid database option is enabled by this change.
