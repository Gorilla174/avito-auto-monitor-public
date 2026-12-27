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

Only recurring Telegram reminders are executable in the current development MVP. Other catalog entries must remain visibly marked as planned until implemented, tested, and enabled by an operator. Initial candidates for the next releases are lead notifications, deadline tracking, daily digests, RSS monitoring, and customer follow-up.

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
- Webhooks are signature-verified and idempotent.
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

The customer API now has a separate `workspace_tasks` table and workspace-scoped endpoints to create, list, pause/resume (configured/paused state only), and delete automation configurations. Every operation checks current workspace membership; viewers are read-only, and members can modify only tasks they created. Cross-workspace task IDs return not found. These records are configuration-only: they are deliberately not consumed by the legacy scheduler and do not send customer notifications yet.

The team API now supports workspace member listing, one-time invitations with a 72-hour expiry, invitation acceptance bound to the invited email, owner-only role changes/removal, and owner/admin invitation creation (only owners can invite administrators). Invitation tokens are returned once to the creator for manual sharing; no email is sent. Tests cover single-use acceptance, email mismatch, admin privilege boundaries, owner-only role changes and removal.

Important limitations: email ownership verification, password reset, CSRF/session-cookie hardening, email delivery, invitation revocation, production-grade audit logging, IP-based abuse throttling, and customer task execution are not implemented. Login now temporarily blocks an email after five failed attempts within a 15-minute window; this is only a basic control and not a substitute for edge-level/IP-based rate limiting. Since email verification is not implemented, invite tokens are a development workflow and do not prove control of the invited mailbox. Existing operator task endpoints still use the legacy API-key guard and remain separate. The new account and configuration APIs are development-only; do not enable public signups or accept payments until the remaining security and operational controls are complete.


## Implementation progress — natural-language workflow planning

A first workspace-scoped planning slice is implemented on the development branch:
- POST /api/workspaces/{workspace_id}/plan requires an authenticated user and verifies workspace membership.
- workflow_planner.py matches plain-language requests against a finite registry of capability IDs.
- The response is a typed proposal: ready, planned, or needs_details, with questions, notices, and an optional validated draft configuration.
- Only the existing reminder capability can produce a draft. Competitor monitoring, lead workflows, orders, documents, reports, and other catalog ideas remain planned.
- The UI can save a ready reminder draft into the current workspace, but saving does not execute it.

This is a deterministic rules-based prototype, not a connected language model. The next AI stage must use an approved provider, validate structured output against the registered capability schemas, and never execute model-generated code. Tenant-aware execution and notification routing are still release blockers.
