# TaskPilot PostgreSQL migration and zero-cost rollout

## Current safety state

- SQLite remains the default backend when `DATABASE_URL` is absent.
- PostgreSQL is opt-in. Setting `DATABASE_URL` in the running app switches the backend.
- The one-time migration script refuses a non-empty PostgreSQL destination.
- The migration copies rows in foreign-key dependency order and verifies per-table row counts and SHA-256 content hashes before committing.
- Do not set `DATABASE_URL` on the live FadeHost app until the one-off migration has completed and the PostgreSQL integration CI is green.

## CI coverage

The TaskPilot workflow runs the SQLite unit suite and a disposable PostgreSQL 17 integration test. The integration test exercises repeated schema initialization, tenant registration/login, workflow creation and run history, durable queue enqueue/claim/complete, webhook authentication and event delivery, encrypted integration metadata, audit events, and free-plan entitlements.

## One-time migration on FadeHost

1. Keep the live app on SQLite. Do not set its `DATABASE_URL` yet.
2. The configured default SQLite file is `/data/storage/taskpilot.sqlite3` when FadeHost's `/data` volume is mounted. This is a code default, not proof of the file currently used by the running app. If `TASKPILOT_DB` or `TASKPILOT_DATA_DIR` is customized, use the actual configured path. Confirm the file exists and create/verify a restorable backup before migration.
3. In the app's Settings → Environment variables, add `TASKPILOT_MIGRATION_DATABASE_URL` with the private PostgreSQL connection URL. Do not enable public database access. This variable is read only by the one-off migration process; the live app continues using SQLite because `DATABASE_URL` remains unset.
4. Run the migration only through a supported one-off command facility that can access both the app checkout and the persistent volume. The Terminal was shown as locked in the current free-plan UI, and a Schedules tab was not visible, so do not assume either facility is available. If no free one-off command facility is available, stop here; do not upgrade or trigger a deployment just to attempt migration. Ask FadeHost support whether they can run the guarded command once, or wait until a supported free execution path is available. The command, once the exact checkout path and SQLite file path are confirmed, is:
   `TASKPILOT_MIGRATION_DATABASE_URL=<private-url> TASKPILOT_SQLITE_SOURCE=<confirmed-sqlite-path> python <confirmed-checkout-path>/taskpilot/backend/migrate_sqlite_to_postgres.py`
   Do not paste the URL into GitHub, chat, logs, or screenshots.
5. Confirm the command output says `TaskPilot SQLite -> PostgreSQL migration verified` and lists every table. The script first creates and integrity-checks a timestamped SQLite safety copy, refuses a non-empty PostgreSQL destination, and rolls back PostgreSQL writes if row/hash verification fails.
6. Only after successful migration, set `DATABASE_URL` on the main app to the same private PostgreSQL URL and redeploy once.
7. Verify login, workspace isolation, workflows, queue claims, webhooks, integration connections, audit history, and AI usage.
8. Keep the SQLite copy unchanged until the PostgreSQL deployment has been verified. Rollback means removing `DATABASE_URL` and redeploying the previous app configuration.

Never place the database URL in GitHub source, commits, issue comments, screenshots, or chat. Do not enable public database access.

## Free-tier architecture

The FadeHost free app slot is retained. The worker remains an in-process background thread in the single app because a second independent Worker app would require another app slot. PostgreSQL provides cross-process database locking for quota and queue claim transactions; this does not remove the need for a separate worker when the product outgrows the free single-app tier.

No payment provider, paid plan, paid app slot, or paid database option is enabled by this change.
