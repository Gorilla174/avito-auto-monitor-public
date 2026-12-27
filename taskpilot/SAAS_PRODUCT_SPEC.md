# TaskPilot SaaS — product specification

Status: implementation baseline, 2026-12-28
Product mode: universal business automation SaaS
Initial market: Russian-speaking small and medium businesses
Client: responsive web app / installable PWA; Telegram is an optional notification and control channel

## Product promise

TaskPilot lets a business owner describe a recurring or event-driven business process, choose a vetted automation, connect the required service, and monitor the result from one workspace. The platform is industry-neutral: workflows are selected by business task, not by industry.

The AI coordinator is an assistant for configuring registered automations. It is not an unrestricted agent and cannot execute arbitrary code or silently perform high-impact actions.

## Customer experience

1. A visitor sees the product, use cases, transparent plans, and a demo.
2. The visitor creates an account and a business workspace.
3. The owner verifies an email or an approved alternative identity channel.
4. The owner selects a template from the catalog.
5. The app explains required permissions before connecting an integration.
6. The owner tests the workflow, chooses its schedule, and activates it.
7. The dashboard shows status, recent runs, errors, usage, and subscription.
8. The owner can invite teammates and assign roles on plans that support teams.

## Product areas

- Overview: activity, active automations, recent runs, usage and service health.
- Catalog: searchable templates with explicit availability, required integrations, input schema, and pricing eligibility.
- Automation builder: validated forms first; natural-language AI planning after the safe template workflow is established.
- Automations: lifecycle controls, schedule, configuration, run history, retry and pause.
- Integrations: connect/disconnect providers, permission scopes, health and reauthorization.
- Team: invitations, workspace membership, roles and audit history.
- Billing: plan, limits, invoices/payment state, cancellation and renewal status.
- Settings: workspace profile, security, notification preferences and data export/deletion.
- Admin console: customer support view with audited, least-privilege access.

## Initial automation scope

The current development MVP supports tenant-scoped recurring Telegram reminders, inbound webhook notifications, and registered workflows with manual, webhook, and scheduled triggers. Workflow actions include Telegram messages, internal journal entries, and configured SMTP/HTTPS integrations. Other catalog entries must remain visibly marked as planned until their source connectors, handlers, permissions, and tests are implemented.

## Subscription model

The product will use recurring subscriptions with a free entry tier and paid tiers. Proposed prices are hypotheses for customer interviews, not final public offers:

- Free: limited trial usage and a small number of active workflows.
- Starter: individual/small business usage and basic workflow limits.
- Business: higher limits, more integrations and team collaboration.
- Professional: larger quotas, advanced controls and priority support.

Exact prices, quotas, trial length, payment provider, taxes, and refund rules must be validated before checkout is enabled. Never collect or store raw card data; use a payment provider's hosted checkout and verified webhooks. Access must be granted from verified payment state, not from a browser redirect.

## Multi-tenant security requirements (release blockers)

- Every customer-owned row is scoped to a tenant/workspace; every query is tenant-scoped server-side.
- A user may access only workspaces to which they have an active membership.
- Roles are enforced on the server: owner, admin, member, viewer.
- Passwords use a modern password-hashing function with per-password salt; sessions are revocable, expiring, and stored securely.
- Email verification, login throttling, password reset, CSRF protection for cookie sessions, secure cookies, and origin checks are required.
- Integration credentials are encrypted at rest with a managed key; plaintext secrets never appear in logs, errors, analytics, or audit metadata.
- Production webhooks must use signature verification, replay protection, idempotency, rate limits, and secret rotation. The current development connector uses a high-entropy bearer secret plus idempotency and basic rate limiting; it is not production-hardened.
- Task execution is tenant-scoped and isolated; workers must not trust tenant IDs supplied by clients.
- Audit events cover authentication, membership, integrations, billing changes, and workflow lifecycle actions.
- Provide data export and deletion flows and publish privacy/terms/support information before public launch.

## Technical direction

- Keep the existing FastAPI service as the API boundary during early development.
- Move production persistence from SQLite to PostgreSQL before public multi-customer beta.
- Separate API, scheduler, and execution workers; use a durable queue, retries, idempotency keys, and distributed locking.
- Keep task templates as registered, versioned handlers with JSON-schema validation.
- Store integration secrets in a dedicated encrypted credential store.
- Add structured logs, metrics, error tracking, health checks, backups, restore drills, and per-tenant usage metering.
- Keep the PWA client responsive and installable on iOS and desktop; native store apps are not required for the first commercial release.

## Delivery sequence

### Phase 0 — safe development baseline
- Preserve the existing single-operator reminder MVP.
- Keep all work on the dedicated feature branch and do not alter the Avito monitor.
- Agree the tenant model, permissions, workflow contract, billing boundaries, and release gates.

### Phase 1 — account and workspace foundation
- Add registration, login, verification, session management, workspace creation, membership and roles.
- Add automated tests proving that one tenant cannot read or modify another tenant's data.
- Migrate task ownership to tenant IDs before exposing customer task APIs.
- Keep the legacy operator bot on an explicit admin-only path until safely migrated.

### Phase 2 — reliable automation platform
- Add PostgreSQL, durable queue, isolated workers, retries, idempotency and audit events.
- Build integration connection UX and secret encryption.
- Add customer-safe catalog, task configuration, run history and usage quotas.

### Phase 3 — subscriptions
- Integrate a payment provider suitable for the launch geography.
- Add hosted checkout, signed webhooks, plan entitlements, invoices/receipts and cancellation.
- Test payment failure, duplicate webhook, refund, expiration and plan downgrade cases.

### Phase 4 — AI coordinator and public beta
- Translate natural-language requests into validated template configurations only.
- Require explicit confirmation for external messages and other consequential actions.
- Complete security review, privacy/terms, support, backups and incident runbooks.

## Launch gate

TaskPilot is not ready to accept public customers or payments until tenant isolation, authentication, secret protection, payment webhook verification, data lifecycle controls, operational monitoring, backup/restore, and end-to-end tests have passed. The existing MVP is a development prototype only.


## Implementation progress — development branch

The development branch now contains an initial identity/workspace foundation:
- customer account registration and login endpoints;
- scrypt password hashing with a random per-user salt;
- opaque bearer sessions stored as SHA-256 token hashes, with 12-hour expiry and revocation;
- workspace creation and membership-based workspace listing;
- owner membership on workspace creation;
- unit tests for registration, login, invalid passwords, duplicate emails, session revocation, and cross-user workspace listing.

The customer API has a separate `workspace_tasks` table and workspace-scoped endpoints to create, list, activate, pause, inspect run history, and delete automation configurations. Every operation checks current workspace membership; viewers are read-only, and members can modify only tasks they created. Cross-workspace task IDs return not found. Customer reminders are executed by a separate tenant-aware in-process worker and use a workspace-specific Telegram destination; they never use the legacy operator chat ID.

The team API now supports workspace member listing, one-time invitations with a 72-hour expiry, invitation acceptance bound to the invited email, owner-only role changes/removal, and owner/admin invitation creation (only owners can invite administrators). Invitation tokens are returned once to the creator for manual sharing; no email is sent. Tests cover single-use acceptance, email mismatch, admin privilege boundaries, owner-only role changes and removal.

Important limitations: email ownership verification, password reset, CSRF/session-cookie hardening, email delivery, invitation revocation, production-grade audit logging, IP-based abuse throttling, durable execution queues, and production-grade webhook signature verification are not implemented. Login now temporarily blocks an email after five failed attempts within a 15-minute window; this is only a basic control and not a substitute for edge-level/IP-based rate limiting. Since email verification is not implemented, invite tokens are a development workflow and do not prove control of the invited mailbox. Existing operator task endpoints still use the legacy API-key guard and remain separate. The new account and configuration APIs are development-only; do not enable public signups or accept payments until the remaining security and operational controls are complete.


## Implementation progress — natural-language workflow planning

A first workspace-scoped planning slice is implemented on the development branch:
- POST /api/workspaces/{workspace_id}/plan requires an authenticated user and verifies workspace membership.
- workflow_planner.py matches plain-language requests against a finite registry of capability IDs.
- The response is a typed proposal: ready, planned, or needs_details, with questions, notices, and an optional validated draft configuration.
- The reminder capability can produce a validated draft configuration. Competitor monitoring, orders, documents, reports, and other catalog ideas remain planned.
- The UI can save a ready reminder draft into the current workspace; the owner must connect Telegram, test delivery, and explicitly activate it.

This is a deterministic rules-based prototype, not a connected language model. The next AI stage must use an approved provider, validate structured output against the registered capability schemas, and never execute model-generated code. Tenant-aware reminder execution and workspace-specific notification routing now work in the development slice; production durability and hardening remain release blockers.

## Implementation progress — tenant-aware execution and inbound events

Customer Telegram delivery is now separated from the legacy operator bot:
- Each workspace can generate a one-time pairing code; only its hash is stored and it expires after 10 minutes.
- The Telegram bot accepts /connect CODE only in a private chat and binds the chat to the workspace that created the code.
- A workspace can have one current Telegram destination. Pairing codes are 16 hexadecimal characters, one-time, hashed, and expire after 10 minutes; generating a new code invalidates earlier pending codes. Disconnecting Telegram pauses all its customer reminders.
- Owners/admins can test, activate, and pause customer reminders; members can manage only their own configurations; viewers remain read-only.
- A separate worker claims due reminders transactionally, records workspace-scoped run history, retries delivery failures after 5 and 10 minutes, and pauses a reminder after three consecutive failures.

An inbound webhook connector is also implemented:
- Workspace owners/admins can create and revoke endpoints. A high-entropy secret is returned once; only its SHA-256 hash is stored.
- External services send JSON objects to POST /api/inbound/{webhook_id} with Authorization: Bearer <secret>.
- Owners/admins can configure up to 10 exact-match JSON field filters and a safe message template with simple dotted-path placeholders such as `{{lead.name}}`.
- Non-matching events are recorded with outcome `filtered` and are not sent to Telegram.
- Request bodies are limited to 16 KB; per-endpoint rate is limited to 30 events per minute.
- Optional Idempotency-Key suppresses duplicate deliveries and permits retry after a failed delivery.
- Matching events are rendered into a custom notification and sent to the workspace Telegram destination; the event log records a short preview, status, outcome, and error type.
- The dashboard lists integrations, displays the secret only at creation, provides a sample curl request, lets owners/admins edit filters and templates, and shows the event log.

These are development-grade capabilities. The worker runs in-process on SQLite, so only one app replica is supported; a crash after a run is claimed may miss that run. The webhook currently uses bearer-secret authentication rather than HMAC request signatures. PostgreSQL, durable queue/workers, secret rotation, HMAC signatures, audit logs, email verification, password reset, and production abuse controls remain release blockers.

## Универсальный движок сценариев — первая реализация

Единая модель сценария:
- **Триггер:** входящий webhook, ручной запуск или расписание (15 минут — 30 дней).
- **Условия:** проверка вложенных полей JSON с ограниченными операторами eq, ne, exists, gt, gte, lt, lte, contains, starts_with, ends_with, in, is_empty и not_empty; режим AND/OR.
- **Действия:** Telegram, журнал, Email через сохранённое SMTP-подключение и POST JSON в сохранённое HTTPS Bearer API. Внешние подключения выбираются только из хранилища текущей компании; произвольные URL, методы и заголовки не задаются в сценарии.
- **Состояния:** черновик → тестовый запуск без отправки → активен/пауза.
- **История:** отдельные записи запусков и очереди в пределах рабочего пространства.

Все блоки выбираются из конечного реестра обработчиков; пользовательская конфигурация проходит серверную валидацию. Тестовый запуск не отправляет сообщения. События существующего webhook после его штатной обработки дополнительно передаются активным сценариям с триггером webhook.

Для настройки доступен визуальный редактор условий и действий; это ещё не drag-and-drop конструктор. Ветвления, циклы, версии с откатом и распределённая очередь с межпроцессными блокировками остаются следующими этапами. SQLite-очередь и worker пока рассчитаны на один экземпляр приложения. До production-проверок не рекламировать этот слой как готовый промышленный конструктор.


### Расписание как универсальный триггер

Добавлен третий триггер — расписание с интервалом от 15 минут до 30 дней. Активные сценарии подхватывает отдельный цикл customer worker; время следующего запуска фиксируется в базе до передачи на исполнение, чтобы уменьшить риск повторного захвата. Это пока SQLite + один экземпляр приложения: для production потребуется распределённая блокировка и надёжная очередь задач.


## Integration expansion sequence

The workflow engine and integrations are being expanded before the full visual builder. A finite capability registry is now the source of truth for trigger/action metadata and validation. Executable actions are dispatched through provider adapters with injected workspace-scoped capabilities. Current registered actions: Telegram message, internal log, email through a workspace-owned encrypted SMTP connection, and outbound HTTPS through a workspace-owned encrypted Bearer connection. The executor applies public-IP DNS checks, IP pinning, TLS hostname verification, redirect rejection, and bounded request/response sizes. Provider reachability, sender authentication, and production egress policy still require environment-specific validation. The visual builder consumes this registry rather than hard-coding integration capabilities.

Condition evaluation supports explicit AND/OR mode and bounded operators for equality, existence/emptiness, contains/not-contains, starts/ends with, list membership, and numeric comparisons. This remains a deterministic rule engine; it does not evaluate user expressions or code.


## Integration credential security

The tenant-scoped connection vault supports SMTP and HTTPS Bearer API profiles. Secrets are Fernet-encrypted at rest with a server-only `TASKPILOT_ENCRYPTION_KEY`; only safe metadata is exposed to workspace members. Owner/admin roles control create/update/delete. Registered workflow actions can send plain-text email over TLS on ports 465/587 or POST bounded JSON to a saved HTTPS endpoint. The executor re-checks DNS and public IPs, pins the selected IP for TLS, verifies the hostname certificate, rejects redirects, limits request/response sizes, and does not permit user-controlled hosts, ports, methods or headers. These controls are defense-in-depth, not a substitute for production egress policy and independent security review. Key loss means stored credentials are unrecoverable; key rotation requires an explicit re-encryption migration.


## Current development improvements — workspace plans and builder

The development branch now has a server-side entitlement foundation:
- New workspaces default to the Free plan; plan state is stored per workspace.
- The API exposes current plan, usage, limits, and remaining capacity without exposing a plan-change endpoint.
- Development limits are enforced server-side for reminder configurations, workflow drafts, active workflows, integration connections, and invited members.
- Current quota values are implementation defaults for testing, not public commercial pricing. Billing remains disabled; a customer cannot upgrade a plan from the browser.
- The dashboard displays usage against each limit.

The workflow builder now offers a visual condition editor for field paths, comparison operators, and AND/OR logic instead of requiring customers to write a JSON array manually. The schedule interval is shown only when the schedule trigger is selected. Server-side validation remains authoritative.

The rules-based planner has been upgraded to ranked capability matching with confidence metadata and ambiguity handling. When a request could mean multiple automation types, it asks for clarification rather than silently selecting one. This remains a deterministic rules engine, not a connected LLM; provider integration and structured-output validation are still future work.

New automated tests cover quota accounting, workspace-scoped usage, free-plan limits, and cross-workspace API isolation. These changes do not constitute production certification; the full test suite and runtime release gates must pass before deployment.

The catalog UI now supports combined text search across template names, descriptions, categories, workflows, and requirements, together with the existing category filters.
