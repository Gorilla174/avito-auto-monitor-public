# TaskPilot AI — MVP 0.1

TaskPilot is a business automation platform prototype: a PWA dashboard, a task catalog, a scheduled task runner, and Telegram notifications.

## What works in this first slice

- Responsive PWA-style web interface.
- Protected API for listing, creating, pausing, resuming, running, and deleting tasks.
- SQLite persistence for tasks and execution history.
- A real scheduled task: recurring Telegram reminder/notification.
- Separate Telegram bot polling for /start and /help; it displays the chat_id needed for notification setup.
- Background scheduler in the API process.
- Bearer API-key protection for all task endpoints.

## Commercial SaaS direction

TaskPilot is being developed as a universal, multi-tenant business automation SaaS with customer workspaces, team roles, a template catalog, usage limits, and recurring subscriptions. The product baseline, security release blockers, and phased delivery plan are documented in [SAAS_PRODUCT_SPEC.md](SAAS_PRODUCT_SPEC.md). This direction does not mean those capabilities are already implemented: the current service remains a single-operator development prototype and must not be offered to paying customers yet.

## Not implemented yet

- Multi-tenant accounts, registration, billing, and customer self-service bot onboarding.
- LLM-based natural-language planning.
- RSS, website, marketplace, document, and vehicle-monitor adapters.
- Distributed workers, a durable queue, and multi-instance scheduling.
- Production deployment and end-to-end tests against a real Telegram bot.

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

All endpoints except `GET /api/health` require:

`Authorization: Bearer <TASKPILOT_API_KEY>`

- `GET /api/catalog`
- `GET /api/tasks`
- `POST /api/tasks` — currently supports `telegram_reminder`
- `POST /api/tasks/{id}/run`
- `POST /api/tasks/{id}/pause`
- `POST /api/tasks/{id}/resume`
- `DELETE /api/tasks/{id}`
- `GET /api/tasks/{id}/runs`

## Public GitHub command bridge

The optional command bridge polls a dedicated public issue and accepts commands only from the exact GitHub login configured in `TASKPILOT_GITHUB_COMMAND_OWNER`. On its first start it records the latest existing comment ID, so historical comments are not executed. Later comments from other authors are ignored.

The bridge reads public issue comments anonymously, so no GitHub token is required. Command results are sent to the configured TaskPilot Telegram chat.

Configure these FadeHost environment variables:

- `TASKPILOT_GITHUB_REPO` — `Gorilla174/avito-auto-monitor-public`.
- `TASKPILOT_GITHUB_ISSUE` — `19`.
- `TASKPILOT_GITHUB_COMMAND_OWNER` — your exact GitHub login, currently `Gorilla174`.
Send `/start` to the TaskPilot Telegram bot once after deployment. The bot stores your chat ID in the app's SQLite database automatically; no manual chat-ID environment variable is required.

Supported commands in Issue #19:

- `/help`
- `/status`
- `/tasks`
- `/reminder 60 | Daily report | Send the daily report`
- `/pause TASK_ID`
- `/resume TASK_ID`

Do not post secrets or personal data in the public issue. Arbitrary shell/code, task deletion, server restart, and environment-variable changes are not supported. The bridge uses GitHub's unauthenticated public API (polling about once every 70 seconds) and does not need a GitHub token. The TaskPilot Telegram bot token and chat ID must be configured on FadeHost to receive command results.

## Important security boundary

This is a single-operator development MVP, not a public multi-customer service. Do not expose it directly to the internet or give customers the shared API key. Before public launch we must add real user authentication, per-tenant authorization, secret encryption, rate limits, audit logs, a durable queue, and isolated workers.

Scheduled jobs run inside the API process. Run exactly one application worker/replica until the scheduler is moved to a separate worker with distributed locking.


## Business automation catalog

The dashboard catalog is grouped by business area and clearly separates implemented features from roadmap items.

Currently executable:
- **Recurring Telegram reminders** — create, schedule, pause, resume, run, and inspect run history.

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


## Natural-language workflow planner — first development slice

The customer workspace now has a **Describe a task** panel. An authenticated user can submit a plain-language request to the workspace-scoped planning endpoint. The current planner is deterministic and rules-based (rules_v1), not an LLM:
- it matches requests to registered capability IDs;
- it returns clarifying questions for ambiguous requests;
- it marks roadmap capabilities as planned and never pretends they can run;
- for the currently registered reminder capability, it can create a configuration draft with a parsed interval;
- saving a draft stores configuration only. It does not activate or execute a customer workflow.

The planner never generates code and never invokes arbitrary tools. A future LLM adapter must produce the same validated plan contract and remain limited to registered handlers. Customer execution, tenant-specific Telegram destinations, and reliable workers remain unimplemented.
