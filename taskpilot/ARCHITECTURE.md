# TaskPilot architecture

## Product model

TaskPilot is a universal, multi-tenant business automation platform. A company describes a business task or selects a registered capability, connects the required channel/source, configures the workflow, and monitors its execution from one workspace.

The planner is a constrained configuration assistant. It may select only registered capabilities and validated fields. It must never generate executable code, call arbitrary tools, or treat content received from external sources as trusted instructions.

## Current development components

1. **PWA dashboard** — customer accounts, workspaces, catalog, natural-language task planning, automation lifecycle, Telegram pairing, webhook settings, and run/event history.
2. **FastAPI application** — authenticated workspace APIs, tenant membership checks, webhook receiver, and legacy operator endpoints kept separate.
3. **Identity and workspace layer** — password hashing, expiring hashed sessions, owner/admin/member/viewer roles, and tenant-scoped configuration.
4. **Rules-based planner** — matches requests to a finite capability registry and returns clarification questions or a validated draft. It is not yet connected to an LLM.
5. **Customer reminder worker** — claims due workspace tasks transactionally from SQLite, sends only through that workspace's Telegram destination, records runs, retries transient failures, and pauses after repeated delivery failures.
6. **Inbound webhook connector** — authenticates each workspace endpoint with a high-entropy Bearer secret, applies optional JSON-path filters and a safe message template, enforces request/rate limits, deduplicates with Idempotency-Key, and sends matching events to the workspace Telegram destination.
7. **Legacy operator scheduler/bot** — remains on a separate API-key/admin-chat path and does not receive customer tasks or customer destinations.

## Supported customer capabilities

### telegram_reminder

The owner/admin pairs one private Telegram chat to the workspace with a one-time 16-hex-character code. The code hash is stored, it expires after 10 minutes, and a newer code invalidates earlier pending codes. The user saves a reminder draft, connects Telegram, tests delivery, and explicitly activates the schedule. The customer worker records run history and retries failed sends after 5 and 10 minutes; three consecutive failures pause the workflow.

### webhook_notifications

An owner/admin creates an endpoint and receives its high-entropy secret once. Only the secret hash is stored. External services send JSON objects to POST /api/inbound/{webhook_id} with Authorization: Bearer <secret>. The owner can configure up to ten exact-match JSON-path filters and a message template using a limited set of JSON placeholders. Payload size is limited to 16 KB and each endpoint to 30 events per minute. Idempotency-Key suppresses duplicates and permits retries after failed deliveries. Only a short event preview is retained.

## Current operational limits

- SQLite and in-process workers are development infrastructure, not a durable distributed queue. Run one application replica only.
- A process crash after a scheduled run is claimed may miss that run; stale-run recovery is not implemented.
- One Telegram destination is supported per workspace.
- Webhook authentication uses a high-entropy Bearer secret, not HMAC signatures. Secret rotation, delivery queues, and IP/edge abuse controls remain outstanding.
- The planner uses deterministic rules, not a connected language model.
- Only reminders and inbound webhook notifications are executable. RSS, website, marketplace, vehicle, document, email, CRM read/write, and multi-step conditional workflows remain planned.
- No public paid onboarding or checkout until security, operations, billing, and data lifecycle release gates are complete.

## Target production architecture

- Responsive PWA / mobile-friendly web client.
- FastAPI API boundary with verified identity and workspace authorization.
- PostgreSQL with tenant-scoped rows and schema migrations.
- Durable queue, isolated scheduler/workers, distributed locks, retries, dead-letter handling, and idempotent execution.
- Versioned task registry with JSON-schema validation and narrowly scoped handlers.
- Provider adapters for webhooks, RSS, approved public web monitors, CRM, email, files, and messaging channels.
- AI planner behind a provider abstraction; structured output must validate against registered workflow schemas before any draft can be saved.
- Encrypted integration credentials, signed inbound webhooks, secret rotation, audit logs, quotas, usage metering, and payment entitlements.
- Metrics, error tracking, health checks, backups, restore drills, and operational runbooks.

## Data model

- **users / sessions** — customer identities and revocable sessions.
- **workspaces / memberships** — tenant boundary and role membership.
- **workspace_tasks** — validated customer automation configuration.
- **workspace_task_runtime** — activation, schedule, failure counters, and last/next run timestamps.
- **workspace_task_runs** — execution history per workspace/task.
- **workspace_telegram_destinations / pairings** — one linked private Telegram destination per workspace and hashed one-time pairing codes.
- **workspace_webhooks / workspace_webhook_events** — webhook secret hashes, filters, templates, idempotency, rate-limit history, and delivery outcomes.
- **audit_events** — planned production record of authentication, membership, integration, billing, and workflow lifecycle changes.

## Safety and autonomy

Autonomous execution is limited to pre-registered handlers and explicit workspace permissions. Monitoring and scheduled notifications may run after owner activation. Sending messages to external parties, modifying customer records, purchases, payments, deleting data, or publishing content requires stronger policy checks and, where appropriate, confirmation.

## Scaling path

1. **Current development slice:** tenant accounts, reminder execution, Telegram pairing, inbound webhook notifications, run/event history, rules-based planner.
2. **Connector expansion:** RSS and safe public-source monitors, generic CRM/form adapters, filters, transformations, and multi-step workflows.
3. **AI coordinator:** provider abstraction, structured workflow plans, schema validation, safe clarification and draft editing.
4. **Commercial foundation:** PostgreSQL, durable workers, secrets vault, audit logs, email verification, password reset, billing, quotas, and support operations.
5. **Public release:** security review, privacy/terms, backups/restore, incident response, and end-to-end testing.

## Integration registry (development)

Workflow triggers and actions are described by a finite registry. The API exposes authenticated capability metadata at `GET /api/integrations/registry`; the workflow builder reads this registry rather than defining action choices independently. Each executable action has a provider name, field schema, availability flag, validation, and an injected executor. Current executable actions are Telegram message delivery and internal log recording. Email and outbound HTTP are visible as planned but disabled until their connection vault and network-security requirements are implemented. Unknown actions and arbitrary code are rejected.

The workflow engine also supports AND/OR condition evaluation and extended safe operators: equality/inequality, exists/empty, contains/not-contains, starts/ends with, membership in a bounded list, and numeric comparisons.


## Encrypted integration connections

Customer service credentials are stored in the tenant-scoped `workspace_integrations` table. Non-secret configuration is stored separately from credentials; credential JSON is encrypted with Fernet before persistence. The key is supplied only through the server environment variable `TASKPILOT_ENCRYPTION_KEY`, never committed to Git or stored in SQLite. The API exposes connection metadata only and never returns credentials. Connection creation, update, and deletion are owner/admin-only; listing is workspace-member scoped. Current connection profiles are SMTP and HTTPS Bearer API. Registered workflow actions can use these connections through a workspace-scoped executor. SMTP uses TLS only on ports 465/587, DNS is rechecked at send time, and the connection is pinned to a public resolved IP while preserving certificate hostname verification. HTTPS uses bounded POST JSON only, rechecks and pins DNS, and rejects redirects. The workflow definition cannot override host, port, HTTP method, headers or credentials. These controls are defense-in-depth and do not replace production egress policy or independent security review. Losing/changing the Fernet key without a migration makes stored credentials undecryptable.
