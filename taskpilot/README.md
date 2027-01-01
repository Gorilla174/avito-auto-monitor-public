# TaskPilot AI — MVP 0.1

> **Актуальный статус на 01.01.2027.** Этот README содержит исторические заметки ранних этапов; если ниже встречается противоречие, ориентируйтесь на этот блок и фактическую конфигурацию текущей ветки.
>
> - Рабочая ветка: `feature/taskpilot-postgresql`. PostgreSQL-подключение реализовано через `DATABASE_URL`; SQLite остаётся локальным резервным режимом и используется в части старых диагностических описаний. Перед выпуском нужно отдельно подтвердить конфигурацию конкретного хостинга и резервное восстановление.
> - Telegram-бот, привязка чата компании, регулярные напоминания, пауза/возобновление и доставка уведомлений проверены вручную в действующем окружении.
> - Универсальный движок, расписания, webhook, очередь, реестр интеграций, учёт AI-запросов и мультиарендность присутствуют в коде; это не означает, что все внешние интеграции готовы для клиентов.
> - PR №21 (разбор русскоязычных интервалов) и PR №22 (CI на рабочей ветке) объединены. CI включает компиляцию Python, проверку синтаксиса frontend JavaScript, unit-тесты и интеграционный тест PostgreSQL.
> - LLM-планировщик включается только при наличии серверного ключа провайдера. Без ключа работает безопасный rule-based fallback. Ключи и пароли не хранить в Git и не отправлять в чат.
> - Отправка транзакционной почты, платёжная система/подписки, production-проверка безопасности, мониторинг, резервное копирование/восстановление и полноценный запуск в нескольких экземплярах остаются отдельными релизными задачами.
> - Не принимать оплату и не размещать реальные данные клиентов до прохождения этих проверок. Не считать deploy завершённым только по успешному CI: нужен smoke-тест самого хостинга.

TaskPilot is a business automation platform prototype: a PWA dashboard, a task catalog, a scheduled task runner, and Telegram notifications.

## What works in this first slice

- Responsive PWA-style web interface.
- Protected API for listing, creating, pausing, resuming, running, and deleting tasks.
- SQLite persistence for tasks and execution history.
- A real scheduled task: recurring Telegram reminder/notification.
- Tenant-specific Telegram pairing and customer reminder execution, separate from the legacy operator chat; reminders can be test-sent before activation.
- Inbound webhook notifications from CRM/forms/external systems with per-workspace secrets, idempotency, rate limits, and event history.
- Visual workflow conditions with AND/OR logic, schedule trigger configuration, and server-side validation.
- Per-workspace Free/Starter/Business/Professional entitlement model with server-enforced development quotas and a usage panel; billing is deliberately disabled.
- Separate Telegram bot polling for /start, /help, and one-time /connect pairing.
- Background schedulers in the API process.
- Bearer API-key protection for all task endpoints.

## Commercial SaaS direction

TaskPilot is being developed as a universal, multi-tenant business automation SaaS with customer accounts, workspaces, team roles, a template catalog, tenant-scoped reminders, inbound webhooks, usage limits, and recurring subscriptions. The product baseline, security release blockers, and phased delivery plan are documented in [SAAS_PRODUCT_SPEC.md](SAAS_PRODUCT_SPEC.md). The current implementation is still a development prototype and must not be offered to paying customers yet.

## Remaining work before a commercial launch

- Configure a supported transactional email provider and verified sender; verification and password-reset flows exist, but outbound email delivery is not configured in the current hosting environment.
- Billing, payment-provider integration, verified payment webhooks, invoices/receipts, and customer plan upgrades. Server-side development quotas and usage display are implemented; commercial billing is not.
- A connected LLM provider for natural-language planning; the current ranked planner is deterministic, asks for clarification on ambiguous requests, and does not generate or execute code.
- RSS, website, marketplace, document, and vehicle-monitor adapters.
- PostgreSQL and a dedicated distributed worker/scheduler architecture; the current durable queue and rate limits use SQLite and require a single application replica.
- Production deployment validation, monitoring, backup/restore drills, and end-to-end tests against a customer Telegram bot.
- Final security review, legal pages, customer support process, and data export/deletion workflows.

The existing Avito monitor is deliberately left untouched. Its parsers will later be integrated behind a dedicated vehicle-monitor adapter after their inputs, rate limits, and per-customer isolation are reviewed.

## Local run

Requires Python 3.11+.

1. Create a separate Telegram bot with BotFather. Start it in Telegram and copy the chat_id shown by /start.
2. Set environment variables:

```bash
export TASKPILOT_API_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export TASKPILOT_BOT_TOKEN="..."
export TASKPILOT_CHAT_ID="..."
```

3. Install and start:

```bash
cd taskpilot/backend
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --host 127.0.0.1 --port 8000
```

4. Open http://127.0.0.1:8000 and paste the API key into the dashboard.

If Telegram variables are missing, the dashboard and task CRUD still work, but task execution will report that Telegram is not configured.

## API

API authentication is split by purpose:

- Legacy operator endpoints use `Authorization: Bearer <TASKPILOT_API_KEY>`.
- Customer workspace endpoints use the signed-in user's session bearer token.
- `POST /api/inbound/{webhook_id}` uses the workspace webhook's one-time secret in `Authorization: Bearer <secret>`.

Legacy operator endpoints:
- `GET /api/catalog`
- `GET /api/tasks`
- `POST /api/tasks` — currently supports `telegram_reminder`
- `POST /api/tasks/{id}/run`, `/pause`, `/resume`
- `DELETE /api/tasks/{id}`
- `GET /api/tasks/{id}/runs`

Customer endpoints include account/workspace management, `GET/POST /api/workspaces/{id}/tasks`, task `/activate`, `/pause`, `/runs`, Telegram pairing, and webhook management. Inbound webhook events are accepted at `POST /api/inbound/{webhook_id}`.

## Public GitHub command bridge

The optional command bridge polls a dedicated public issue and accepts commands only from the exact GitHub login configured in `TASKPILOT_GITHUB_COMMAND_OWNER`. On its first start it records the latest existing comment ID, so historical comments are not executed. Later comments from other authors are ignored.

The bridge reads public issue comments anonymously, so no GitHub token is required. Command results are sent to the configured TaskPilot Telegram chat.

Configure these FadeHost environment variables:

- `TASKPILOT_GITHUB_REPO` — `Gorilla174/avito-auto-monitor-public`.
- `TASKPILOT_GITHUB_ISSUE` — `19`.
- `TASKPILOT_GITHUB_COMMAND_OWNER` — your exact GitHub login, currently `Gorilla174`.
For a fresh deployment, set `TASKPILOT_CHAT_ID` to the operator's private Telegram chat ID. Public `/start` never grants legacy operator privileges. Customer workspaces connect their own destination by generating a one-time code in the dashboard and sending `/connect CODE` to the bot.

Supported commands in Issue #19:

- `/help`
- `/status`
- `/tasks`
- `/reminder 60 | Daily report | Send the daily report`
- `/pause TASK_ID`
- `/resume TASK_ID`

Do not post secrets or personal data in the public issue. Arbitrary shell/code, task deletion, server restart, and environment-variable changes are not supported. The bridge uses GitHub's unauthenticated public API (polling about once every 70 seconds) and does not need a GitHub token. The TaskPilot Telegram bot token and chat ID must be configured on FadeHost to receive command results.

## Important security boundary

This is a multi-tenant development prototype, not a public commercial service. Do not accept paying customers or expose the developer API key. Before public launch we must complete email verification, session hardening, secret encryption/rotation, HMAC webhook signatures, IP/edge rate limits, audit logs, PostgreSQL, a durable queue, isolated workers, backup/restore, and a security review.

Scheduled jobs run inside the API process. Run exactly one application worker/replica until the scheduler is moved to a separate worker with distributed locking.


## Business automation catalog

The dashboard catalog is grouped by business area and clearly separates implemented features from roadmap items.

Currently executable in the development prototype:
- **Recurring Telegram reminders** — company-specific Telegram pairing, test delivery, schedule, activation, pause, execution history, retry, and automatic pause after repeated delivery failures.
- **Inbound webhook notifications** — create a per-workspace secret endpoint, accept JSON events from CRM/forms/external services, apply exact-match JSON filters and safe message templates, deliver to that workspace's Telegram chat, deduplicate requests with Idempotency-Key, and inspect the event log.

Planned integrations (not executable yet):
- New lead notifications and lead-response follow-up.
- Customer follow-up reminders.
- Order status and deadline monitoring.
- Daily management digest.
- Incoming document extraction.
- RSS/news and competitor monitoring.
- Vehicle listing monitoring through a separate adapter.

Roadmap cards describe intended workflows and required integrations. They must not be presented to customers as active features until the relevant connector, data model, permissions, and tests are implemented.


## Workspace teams (development only)

The customer workspace API supports listing members, creating 72-hour single-use invitation tokens, accepting invitations while signed in with the invited email address, and owner-managed role changes/removal. Owners and admins can invite members/viewers; only owners can invite admins or change/remove members. Invitation tokens must be shared manually: outbound email delivery is not configured. Email verification and production security controls remain outstanding, so this is not ready for public customer onboarding.


## Optional multi-provider LLM planner — development integration

The planner supports a fixed allowlist of OpenAI-compatible providers and tries configured providers in order. It never accepts arbitrary endpoint URLs from users:
- OpenRouter: `TASKPILOT_LLM_API_KEY`; optional model `TASKPILOT_LLM_MODEL` (default `openrouter/free`).
- OpenAI: `TASKPILOT_OPENAI_API_KEY`; optional model `TASKPILOT_OPENAI_MODEL` (default `gpt-4o-mini`).
- `TASKPILOT_LLM_PROVIDER_ORDER` controls failover order, for example `openrouter,openai`. Only providers with configured server-side keys are attempted.
- Each provider has a fixed HTTPS endpoint. Requests use strict JSON-schema output and server-side capability allowlisting; the model cannot create code, invoke tools, select arbitrary connectors, or mark roadmap capabilities as executable.
- If a provider fails, the next configured provider is tried. If all fail or no keys are configured, the deterministic local rules planner remains available.
- Authenticated status endpoint: `GET /api/workspaces/{workspace_id}/ai/status`. It reports provider names and model IDs, never API keys.
- Task text is sent to the configured external provider. Do not send passwords, API keys, or personal/customer data until provider, selected model, retention rules, and legal basis have been reviewed.
- OpenRouter free models have low shared limits (50 requests/day without purchased credits) and are not a production SLA. Provider/model terms and geographic availability must be checked before commercial use. See [free-model limits](https://openrouter.ai/docs/api_reference/limits), [provider data policies](https://openrouter.ai/docs/guides/privacy/provider-logging), and [Terms](https://openrouter.ai/terms).
- This adapter is for controlled development/testing. Do not enable it for paying customers until model licensing, data processing, rate limits, reliability, and fallback behavior have been approved.
## AI usage and cost ledger — development slice

Every workspace natural-language planning request is recorded without storing the submitted task text. The ledger records the workspace, requesting user, provider, model, token counts, provider-reported USD cost (when supplied), status, and timestamp. The authenticated endpoint `GET /api/workspaces/{workspace_id}/ai/usage` returns current-month and lifetime totals plus per-provider aggregates; only workspace owners and admins can view it. The dashboard shows the same statistics.

Cost is deliberately not estimated from a hard-coded price list. If a provider response omits cost, the request is counted and its token usage is retained, but cost is shown as unknown. Rules-only fallback requests are also counted toward the planner-request quota and are labelled `rules_fallback`; they do not claim an AI token cost. Monthly planner-request limits are enforced before planning and atomically reserved in SQLite to prevent concurrent requests from exceeding a workspace quota. Current development limits are Free — 20, Starter — 200, Business — 1,000, Professional — 5,000 requests per workspace per month. All workspaces currently remain on Free because billing and plan upgrades are not enabled. This ledger is not an invoice: paid overages, currency conversion, and payment collection remain disabled.

## Natural-language workflow planner — first development slice

The customer workspace now has a **Describe a task** panel. An authenticated user can submit a plain-language request to the workspace-scoped planning endpoint. The current planner is deterministic and rules-based (rules_v1), not an LLM:
- it matches requests to registered capability IDs;
- it returns clarifying questions for ambiguous requests;
- it marks roadmap capabilities as planned and never pretends they can run;
- for the currently registered reminder capability, it can create a configuration draft with a parsed interval;
- saving a draft stores configuration only. It does not activate or execute a customer workflow.

The planner never generates code and never invokes arbitrary tools. It now recognizes the supported inbound webhook capability and directs the owner to the integration panel. A future LLM adapter must produce the same validated plan contract and remain limited to registered handlers. Customer reminder execution and workspace-specific Telegram destinations are implemented in a development-grade in-process worker; durable workers and multi-instance scheduling remain unimplemented.

## Tenant-aware customer execution — development slice

Customer reminders are now executed by a separate in-process worker and never use the legacy operator chat ID:
- A workspace owner/admin creates a one-time Telegram pairing code in the dashboard.
- The company opens the TaskPilot bot in a private chat and sends /connect CODE.
- The code is stored as a hash, expires after 10 minutes, and can be consumed once.
- Each workspace has its own Telegram destination. Activating a reminder requires that destination.
- The worker claims due tasks transactionally from SQLite, records run history, retries delivery failures with short backoff, and automatically disables a task after three consecutive failures.
- Disconnecting Telegram pauses all reminders for that workspace.

This is an early single-process SQLite worker, not a durable distributed queue. A process crash after a run is claimed may miss that run; use one application replica only until PostgreSQL and a durable worker/queue are implemented.

## Inbound webhook connector — development slice

Workspace owners/admins can create and revoke inbound webhook integrations. The secret is returned once and only its SHA-256 hash is stored. External systems send JSON via HTTPS POST with Authorization: Bearer <secret>. Payloads are limited to 16 KB, each endpoint is limited to 30 events per minute, and an optional Idempotency-Key prevents duplicate delivery. Events are logged with a short preview, not the full payload. Delivery is sent to the Telegram destination paired to that workspace.

Each webhook can now define exact-match JSON filters (for example `event.type=lead.created`) and a safe message template (for example `Новая заявка: {{lead.name}}`). Non-matching events are recorded as filtered and are not sent to Telegram. Templates support only JSON field placeholders; arbitrary code and template expressions are not evaluated. The current webhook uses a high-entropy bearer secret, not an HMAC signature. Do not treat it as a production integration until signature verification, secret rotation, audit controls, and operational hardening are complete.

## Universal workflow engine — first development slice

The customer API now supports reusable, workspace-scoped workflows built from registered blocks:
- Triggers: inbound webhook events and explicit manual runs.
- Conditions: nested JSON field checks using equals/not-equals, exists, numeric comparisons, and contains.
- Actions: Telegram message with safe field placeholders, or an execution-log entry.
- Lifecycle: create draft, dry-run test without sending messages, activate/pause, manual run, and per-workflow execution history.
- Webhook events are dispatched to active webhook-triggered workflows after the existing webhook notification path succeeds.
- Every workflow is validated against a finite registry. Unknown keys, unsupported triggers/actions, oversized step lists, and arbitrary code are rejected.

The dashboard now has a structured workflow editor and run controls; it is not yet a visual drag-and-drop canvas. Scheduled triggers, outbound HTTP actions, branching/loops, durable queues, and editing/version rollback are not implemented. Workflow execution is synchronous inside the API process and inherits the current single-instance SQLite limitations. Do not expose it as a production service yet.


### Расписание как универсальный триггер

Добавлен третий триггер — расписание с интервалом от 15 минут до 30 дней. Активные сценарии подхватывает отдельный цикл customer worker; время следующего запуска фиксируется в базе до передачи на исполнение, чтобы уменьшить риск повторного захвата. Это пока SQLite + один экземпляр приложения: для production потребуется распределённая блокировка и надёжная очередь задач.


## Workflow engine and integrations

The universal workflow engine now uses a finite integration registry. The authenticated endpoint `GET /api/integrations/registry` supplies the builder with supported triggers and action metadata. Telegram delivery and internal logging are executable; email and outbound HTTP are explicitly marked planned/disabled. No arbitrary code or untrusted action parameters are executed. This is still a development prototype, not a production integration marketplace.

The workflow builder supports matching all conditions (AND) or any condition (OR). The engine also supports text prefix/suffix, list membership, empty/not-empty, contains/not-contains, and numeric comparisons; these are validated before saving.


## Integration connection vault (development)

- Customer connections are scoped to a workspace and isolated by membership checks.
- SMTP and HTTPS Bearer API connection profiles are currently supported for credential storage.
- Secret fields are encrypted with Fernet; the database stores ciphertext only. The API never returns secret values.
- Configure `TASKPILOT_ENCRYPTION_KEY` as a secret environment variable before creating connections. Generate a key with:

  ```bash
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```

  Keep a secure backup of this key outside the repository. Do not rotate or replace it without a credential re-encryption migration. If the key is lost, stored credentials cannot be recovered.
- Routes: `GET/POST /api/workspaces/{workspace_id}/connections`, `PATCH/DELETE /api/workspaces/{workspace_id}/connections/{connection_id}`.
- Only workspace owners/admins may create, update, or delete connections. All members may list safe metadata; secrets are never returned.
- This is a credential vault, not a live connector runtime yet. Email and HTTP actions remain disabled. Before outbound calls, implement DNS/IP checks on every resolution, private/loopback/link-local/metadata blocking, redirect validation, egress policy, bounded response sizes/timeouts, audit logging, and provider-level tests.
- For a local or deployed instance, the API returns HTTP 503 for connection creation until `TASKPILOT_ENCRYPTION_KEY` is configured.


### Durable workflow execution queue

- Manual, scheduled, and inbound-webhook workflow triggers are persisted as workspace-scoped jobs before dispatch.
- Queue claims are transactional; worker leases allow recovery after a process crash; duplicate trigger delivery is suppressed with per-workspace idempotency keys.
- Transient execution failures retry with exponential backoff (5 seconds up to 15 minutes), up to five attempts. Permanent configuration/type errors go to the dead-letter state immediately.
- Queue history is available through `GET /api/workspaces/{workspace_id}/workflows/{workflow_id}/jobs`.
- Delivery is **at-least-once**, not exactly-once: a process crash after a provider accepts an external side effect but before queue acknowledgement can repeat that side effect. Use provider idempotency where supported.
- This SQLite queue is durable only if the hosting platform provides persistent storage for the database file. It is designed for a single application replica; multi-instance production requires PostgreSQL plus a dedicated durable worker/queue service.

## Account security hardening (draft implementation)

The customer account flow now uses opaque server-side sessions in an HttpOnly, SameSite=Lax cookie; the session token is never exposed to JavaScript. Mutating requests carrying the session cookie require a matching double-submit CSRF token. Cookies are Secure by default; set TASKPILOT_COOKIE_SECURE=false only for local HTTP development.

Email verification and password reset use cryptographically random, single-use tokens stored only as SHA-256 hashes, with 30-minute expiry. Password reset uses the existing scrypt password hash, revokes every active session, and consumes outstanding account tokens. Verification is required before login and customer API access.

System email uses the Brevo transactional email API over HTTPS:
- TASKPILOT_BREVO_API_KEY — Brevo API key; store only as a FadeHost secret.
- TASKPILOT_AUTH_EMAIL_FROM — sender address verified in Brevo.
- TASKPILOT_AUTH_EMAIL_FROM_NAME — optional sender display name (defaults to TaskPilot AI).
- TASKPILOT_PUBLIC_URL — public HTTPS origin; FadeHost APP_URL is used automatically, with the TaskPilot URL as a fallback.

The mailer sends only to the fixed Brevo API hostname over port 443, resolves and validates public DNS addresses, pins the TCP connection to one validated address, and verifies TLS for api.brevo.com. Redirects are not followed, request/response sizes are bounded, and provider response bodies and credentials are not exposed in errors. Do not put the API key in Git or send it in chat.

Persistent IP throttling is enforced in SQLite: auth routes have a 10-request/60-second per-IP window; other API routes have 60 requests/60 seconds. Login also retains the per-email failure throttle. If the app is behind a reverse proxy, configure TASKPILOT_TRUSTED_PROXIES with the exact proxy IPs or CIDRs; forwarded IP headers are ignored from untrusted peers. Do not trust arbitrary X-Forwarded-For values.

The workspace audit trail now includes member invitations, accepted invitations, role changes/removals, workflow changes, and integration connection changes. Details are allowlisted metadata only; secrets and payload bodies are dropped. Owners and admins can view the log in the dashboard. The log is application-level metadata history, not an externally immutable compliance ledger.

Before enabling public registration, provision the SMTP secrets and trusted proxy ranges, confirm FadeHost's HTTPS cookie behavior and persistent database storage, run the complete CI suite against the final branch head, and perform a deployment smoke test. Multi-replica rate limiting still requires a shared production datastore (for example PostgreSQL/Redis); SQLite is single-instance only. Do not call this release production-ready until those deployment checks pass.
## FadeHost runtime hardening

When /data exists, TaskPilot stores SQLite at /data/storage/taskpilot.sqlite3 instead of the deploy-reset /data/app checkout. On first startup, if the durable database is absent, the app copies the previous SQLite database with SQLite's online backup API and runs PRAGMA quick_check before using it. TASKPILOT_DATA_DIR may point to another directory inside /data; it is rejected if it points into /data/app. TASKPILOT_DB can override the file path only when it remains in the persistent volume.

After deployment, sign in as the workspace owner and open /api/account/runtime-check. It reports whether the current session was authenticated through the cookie, Secure/host-only cookie settings, the immediate proxy peer IP, whether that peer is in TASKPILOT_TRUSTED_PROXIES, the effective client IP, SQLite integrity, and a write test in the database directory. This is an authenticated owner-only diagnostic. Use the exact immediate proxy peer IP as the trusted proxy entry only after confirming it belongs to FadeHost; if the address is dynamic, ask FadeHost support for its stable proxy CIDR rather than trusting broad private ranges or arbitrary X-Forwarded-For values.

FadeHost app environment variables are managed in Apps → taskpilot-ai → Settings → Environment variables. Saving changes restarts the app. FadeHost documents /data as persistent across deploys/restarts and /data/app as the repository checkout replaced on deploy. It also documents that cookies should be host-only (no Domain attribute); TaskPilot follows this.

Account email configuration uses Brevo's HTTPS API, so FadeHost SMTP ports are not needed:
- TASKPILOT_BREVO_API_KEY — create an API key in Brevo and add it as a secret environment variable.
- TASKPILOT_AUTH_EMAIL_FROM — sender address verified in Brevo.
- TASKPILOT_AUTH_EMAIL_FROM_NAME — optional display name; defaults to TaskPilot AI.
- TASKPILOT_PUBLIC_URL is optional on FadeHost: APP_URL is used automatically, with https://taskpilot-ai.fadehost.app as a fallback.

In Brevo, register and verify the sender/domain before sending transactional messages. Then in FadeHost open Apps → taskpilot-ai → Settings → Environment variables and add the three variables above; saving environment variables restarts the app. The API key is sent only in the HTTPS api-key header to https://api.brevo.com/v3/smtp/email. Keep it only in FadeHost secrets; never put it in Git or chat. This path uses outbound HTTPS port 443, not SMTP ports 465/587.

Do not mark deployment complete until /api/account/runtime-check reports cookie_session_authenticated=true, cookie_secure=true, database_on_persistent_volume=true, sqlite_integrity=ok, sqlite_write_check=ok, and the proxy peer has been verified/configured. A second deploy/restart smoke test is still needed to prove the database survives a real redeploy.

## External workflow action idempotency

Queued workflow executions now keep a persistent per-step ledger for outbound SMTP and HTTPS actions. A successfully completed step is reused from the ledger if the same queue job is retried, rather than sent again. If a worker stops after reserving a step but before recording its result, the step is marked/treated as uncertain and is not automatically replayed; the queue moves that job to dead-letter instead of risking a duplicate side effect.

Outbound HTTPS requests also receive a stable `Idempotency-Key` derived from the queue job and action index. A remote API prevents duplicates only if it implements and honors that header. SMTP has no universal idempotency standard, so uncertain email delivery is blocked for manual investigation rather than retried automatically.

This reduces duplicate side effects but does not provide universal exactly-once delivery: external providers must support idempotency for that guarantee. The action ledger is stored in the same SQLite database and inherits the current single-replica limitation.
