# TaskPilot architecture

## Product model

A customer chooses a capability from a catalog, configures it, grants only the required access, and creates a task. A task has a schedule, status, configuration, execution history, and notification destinations.

The AI coordinator is a future planning layer. It must translate natural-language requests into a validated task specification and select only registered tools. It must never execute arbitrary generated code or treat content fetched from the web as trusted instructions.

## MVP 0.1 components

1. **PWA dashboard** — task catalog, create-task form, task status, run history.
2. **FastAPI application** — validates requests and exposes task lifecycle endpoints.
3. **SQLite repository** — persists tasks and execution records for local/single-instance development.
4. **Scheduler** — checks due tasks and invokes registered task handlers.
5. **Task registry** — maps a known task type to a narrowly scoped handler.
6. **Telegram notifier** — sends completion/failure messages through the Bot API.

## First vertical slice

`telegram_reminder` is the first executable task. The user supplies a title, message, and repeat interval. The scheduler sends that message to the configured Telegram chat and records the result.

The catalog also describes future capabilities, but marks them as planned rather than executable:

- `rss_monitor` — poll a configured public feed, deduplicate items, notify on new entries.
- `website_change_monitor` — compare safe, allowlisted public pages.
- `vehicle_monitor` — adapter around the existing Avito/Drom/Telegram source parsers.
- `document_report` — extract structured information from user-provided documents.

## Target production architecture

- PWA / mobile-friendly web client.
- API gateway and identity service.
- PostgreSQL with tenant_id on every customer-owned record.
- Redis-backed durable queue and isolated workers.
- Scheduler service with distributed locks and retry/backoff policies.
- AI planner that emits a typed, schema-validated execution plan.
- Tool adapters with per-tenant credentials and explicit permission scopes.
- Telegram connector plus optional email and other channels.
- Billing, quotas, usage metering, observability, and audit trail.

## Data model

### tenants
Business workspace, plan, lifecycle status, and timestamps.

### users
Identity, tenant membership, role, and notification preferences.

### integrations
Encrypted provider credentials, granted scopes, health status, and tenant ownership. Secrets must never be stored in plaintext.

### task_templates
Catalog metadata, version, required integrations, input schema, and whether the template is enabled.

### tasks
Tenant, template/type, name, validated configuration, schedule, status, next run, and timestamps.

### task_runs
Task, start/end time, status, retry count, concise result, and safe error code.

### notifications
Tenant, channel, destination reference, delivery status, and timestamps.

### audit_events
Actor, tenant, action, resource, timestamp, and redacted metadata.

## Initial SQLite schema

The executable MVP uses a deliberately smaller local schema in `backend/app.py`: tasks and task_runs. The production schema proposal is in `db/schema.sql`.

## Safety and autonomy

Autonomous execution is limited to pre-registered tools and permissions. Read-only search, monitoring, summarization, and scheduled reports can run unattended once configured. Sending external messages, changing customer records, purchases, payments, deleting data, or publishing content requires a permission policy and, where appropriate, a user confirmation step.

## Scaling path

1. MVP 0.1: single operator, SQLite, one scheduler process, Telegram reminder.
2. MVP 0.2: tenant authentication, integrations, RSS monitor, run history.
3. MVP 0.3: AI task planner, natural-language task creation, vehicle-monitor adapter.
4. Beta: PostgreSQL, queue/worker split, billing, quotas, monitoring, backups.
5. Public release: security review, privacy policy, terms, support and operational runbooks.
