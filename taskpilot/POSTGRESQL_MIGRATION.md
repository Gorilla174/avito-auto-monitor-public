# TaskPilot PostgreSQL migration and zero-cost rollout

## Current safety state

- SQLite remains the default backend when `DATABASE_URL` is absent.
- PostgreSQL is opt-in. Setting `DATABASE_URL` in the running app switches the backend.
- The one-time migration script refuses a non-empty PostgreSQL destination.
- The migration copies rows in foreign-key dependency order and verifies per-table row counts and SHA-256 content hashes before committing.
- Do not set `DATABASE_URL` on the live FadeHost app until the one-off migration has completed and the PostgreSQL integration CI is green.

## CI coverage

The TaskPilot workflow runs the existing SQLite unit suite and a disposable PostgreSQL 17 integration test. The integration test initializes the full application schema and checks registration/login plus case-insensitive email lookup.

## One-time migration on FadeHost

1. Keep the live app on SQLite. Do not set its `DATABASE_URL` yet.
2. The current default SQLite file is `/data/storage/taskpilot.sqlite3` when FadeHost's `/data` volume is mounted. If `TASKPILOT_DB` is customized, use that actual path instead.
3. In the app's Settings → Environment variables, add `TASKPILOT_MIGRATION_DATABASE_URL` with the private PostgreSQL connection URL. Do not enable public database access. This variable is read only by the one-off migration process; the live app continues using SQLite because `DATABASE_URL` remains unset.
4. On the free plan, the app Terminal is unavailable, but the Schedules tab is available. Temporarily add a schedule that runs this command from the app checkout:
   `cd /data/app/taskpilot/backend && TASKPILOT_SQLITE_SOURCE=/data/storage/taskpilot.sqlite3 python migrate_sqlite_to_postgres.py`
   Set it to run once at the next convenient minute using a temporary cron expression, then remove the schedule immediately after it reports success or failure. FadeHost stops scheduled commands after 60 seconds; if migration exceeds that limit, do not repeat blindly—use a supported one-off shell or ask FadeHost support for a migration run.
5. Confirm the command output says `TaskPilot SQLite -> PostgreSQL migration verified` and lists every table. The script first creates and integrity-checks a timestamped SQLite safety copy, refuses a non-empty PostgreSQL destination, and rolls back PostgreSQL writes if row/hash verification fails.
6. Only after successful migration, set `DATABASE_URL` on the main app to the same private PostgreSQL URL and redeploy once.
7. Verify login, workspace isolation, workflows, queue claims, webhooks, integration connections, audit history, and AI usage.
8. Keep the SQLite copy unchanged until the PostgreSQL deployment has been verified. Rollback means removing `DATABASE_URL` and redeploying the previous app configuration.

Never place the database URL in GitHub source, commits, issue comments, screenshots, or chat. Do not enable public database access.

## Free-tier architecture

The FadeHost free app slot is retained. The worker remains an in-process background thread in the single app because a second independent Worker app would require another app slot. PostgreSQL provides cross-process database locking for quota and queue claim transactions; this does not remove the need for a separate worker when the product outgrows the free single-app tier.

No payment provider, paid plan, paid app slot, or paid database option is enabled by this change.
