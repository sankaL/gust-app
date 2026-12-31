# Gust Backend and Database Migration Runbook

**Version:** 1.11
**Last Updated:** 2026-08-12

This runbook governs schema bootstrap, migration rollout, rollback safety, and verification for Gust v1. It applies to local development, CI, and deployed environments.

## Principles

- Treat [database_schema.md](/Users/sankal/Documents/professional/gust-app/docs/database_schema.md) as the schema source of truth.
- Fail closed if the application migration level is behind the required revision.
- Prefer additive and reversible migrations.
- Do not rely on implicit Supabase RLS behavior for backend correctness.
- Keep the backend runtime role free of `BYPASSRLS` if table policies are expected to protect direct Postgres access.
- Never perform destructive same-step rollback assumptions without an explicit backup and recovery plan.

## Local Bootstrap Order

Local development uses a Makefile-managed Docker stack containing only PostgreSQL, the
backend, and the frontend. The Supabase CLI is not part of the routine local stack.

Bootstrap sequence:

1. Ensure `GUST_DEV_MODE=true` in local env files.
2. Start the local stack through the Makefile entrypoint (`make dev`, `make local`, or `make dev local`).
3. If a default port is occupied, let the runtime generator choose an alternate free host port for that service before startup.
4. Reuse the named local PostgreSQL volume; do not reset or rebuild it for routine restarts.
5. Check the current Alembic revision against the repo head and run `alembic upgrade head` only when the local database is behind.
6. Start the backend app only after migration verification succeeds.
7. Start the frontend app against the backend base URL for the local stack.

Guardrails:

- Local development must not connect to hosted production Supabase Auth or the production database.
- Dev mode uses a backend-issued local test-account session; it does not disable authentication, allowlisting, CSRF, origin validation, or explicit user scoping.
- `LOCAL_DEV_AUTH_SECRET` must contain at least 32 characters. Missing or short values fail closed.
- The dev-only issuer and `/auth/session/dev-login` endpoint must remain unavailable unless `GUST_DEV_MODE=true`.
- Password sign-in (`POST /auth/session/login`) is intentionally unavailable in local dev mode. Test the production Supabase password sign-in lifecycle in a dedicated non-local integration environment.
- The local backend must target the current required Alembic revision before it serves traffic.
- Backend startup seeds the local test identity and Inbox. `make dev` then seeds the deterministic dashboard fixture only when the local test account has no tasks; existing local data is preserved on later starts. The explicit dashboard seed target remains available when a reset of the fixture is desired.
- The startup entrypoint must print the chosen local URLs when it falls back to non-default ports.

## Environment Contract

Expected environment classes:

- local dev mode
- CI test mode
- deployed non-production
- deployed production

Migration-sensitive configuration must include:

- application database URL
- migration/admin database URL for DDL-bearing deployed migrations once the runtime role is least-privilege
- Alembic migration path
- required migration revision or startup revision check enablement
- app environment indicator
- dev-mode flag

Secrets must never be hardcoded in migration files, Dockerfiles, or CI workflows.

## Migration Authoring Rules

- Use Alembic for all application schema changes.
- Prefer one logical change set per migration revision.
- Name constraints and indexes explicitly.
- Make ownership and uniqueness invariants machine-checkable wherever feasible.
- Avoid data backfills inside the same revision if they risk long locks; split schema and backfill work when needed.
- New non-null columns on populated tables should be added with a safe staged approach:
  - add nullable column
  - backfill deterministically
  - enforce non-null in a later step
- When changing reminder, recurrence, timezone, or Inbox behavior, update this runbook in the same task.

## Phase 0 Baseline

Phase 0 establishes:

- Alembic environment and startup revision checks
- a baseline revision only if needed for version verification
- documented rollout order and verification steps

Phase 0 does not yet require the full production application schema migration set. The first substantive schema revision lands in Phase 1 and must align with [database_schema.md](/Users/sankal/Documents/professional/gust-app/docs/database_schema.md).

## Phase 1 Revision

Phase 1 introduces `0002_phase1_core_backend` as the required application revision.

That revision establishes:

- the substantive v1 application tables for users, groups, tasks, subtasks, captures, and reminders
- Inbox uniqueness and non-null task group ownership invariants
- named task/capture/reminder/recurrence value constraints
- the persisted `users.timezone` contract used by auth bootstrap and reminder/date resolution

Deployment implication:

- environments must apply `0002_phase1_core_backend` before running the Phase 1 backend, because startup revision checks now require that revision by default

## Phase 2 Revision

Phase 2 introduces `0003_phase2_capture_extraction` as the required application revision.

That revision establishes:

- the canonical `tasks.reminder_at` field used by capture extraction and later task-edit/reminder flows
- compatibility between capture-created task reminders and the dedicated `reminders` table
- the migration floor required by the synchronous capture/transcription/extraction backend

Deployment implication:

- environments must apply `0003_phase2_capture_extraction` before running the Phase 2 backend, because startup revision checks now require that revision by default

## Phase 4 Revision

Phase 4 introduces `0004_phase4_reminders_retention` as the required application revision.

That revision establishes:

- `tasks.capture_id` cleanup compatibility by changing the capture foreign key to `ON DELETE SET NULL`
- the migration floor required by the internal reminder worker and bounded capture-retention cleanup

Deployment implication:

- environments must apply `0004_phase4_reminders_retention` before running the Phase 4 backend, because startup revision checks now require that revision by default

## Phase 8 Revision (Digest Cutover)

Phase 8 introduces `0008_digest_dispatches` as the required application revision.

## Revision 0020 (MCP Agent Access)

`0020_mcp_agent_access` lets each user connect their own AI agent (Meta Muse first) to Gust through the MCP endpoint `POST /mcp` on the existing backend service. It is additive:

- `users.mcp_enabled` (default `false`) and `users.mcp_enabled_at`
- `mcp_access_tokens` (hashed per-user bearer tokens) with forced RLS, the owner policy, and the `FOR SELECT` token-lookup policy keyed on `app.mcp_token_lookup`
- `mcp_audit_events` (one row per write tool call, IDs and codes only) with forced RLS and a token-ownership check
- grants for `gust_app_runtime`: `SELECT, INSERT, UPDATE` on `mcp_access_tokens`, `SELECT, INSERT, DELETE` on `mcp_audit_events`; nothing for `anon` / `authenticated`

The backend's default `REQUIRED_ALEMBIC_REVISION` moves to `0020_mcp_agent_access`. An explicit older value in Railway still passes, because newer revisions are accepted.

### Railway rollout (flag first)

Railway's GitHub auto-deploy ships backend and frontend together when `main` changes, so the runbook's backend-before-frontend order is enforced by the server flag, not by deploy order:

1. Before merging: confirm `MIGRATION_DATABASE_URL` is set on the backend service, a recoverable Supabase backup exists, and `python scripts/prod/check-postgres-rls.py --database-url "$DATABASE_URL"` passes.
2. Add backend variables in Railway: `MCP_SERVER_ENABLED=false`, `MCP_PUBLIC_URL=https://api.gustapp.ca/mcp`. Optional overrides: `RATE_LIMIT_MCP_IP` (default `300/60,3000/3600`), `RATE_LIMIT_MCP_READ_TOKEN` (default `120/60`), `RATE_LIMIT_MCP_WRITE_TOKEN` (default `30/60,500/86400`), `MCP_AUDIT_RETENTION_DAYS` (default `90`). Settings validation refuses to start in production if the flag is on and `MCP_PUBLIC_URL` is missing, not `https`, or not the `/mcp` path.
3. Merge. preDeploy runs `alembic upgrade head` (applies `0020`). With the flag off, `/mcp` returns 404 and `GET /settings/agent-access` returns `available=false`, so the frontend section stays hidden even though it ships in the same deploy.
4. Verify the migration (queries below), then set `MCP_SERVER_ENABLED=true`. The variable change redeploys the backend.
5. Smoke checks from a terminal:
   - `POST /mcp` with no token → `401`, `WWW-Authenticate: Bearer …` with an **https** `resource_metadata` URL
   - `GET /.well-known/oauth-protected-resource/mcp` → `resource` is `https://api.gustapp.ca/mcp`
   - `POST /mcp` with a valid token and `Origin: https://example.com` → `403` (without a token the bearer check answers first with `401`)
   - no `421` responses on `api.gustapp.ca` (a 421 means the MCP host allowlist does not match `MCP_PUBLIC_URL`)
   - optionally rerun the deploy script with `MCP_VERIFY=true`, which fails unless unauthenticated `POST /mcp` answers `401`
6. In Gust Settings → Agent access: turn it on, generate a **Read only** 30-day token, and check it with the MCP Inspector (`npx @modelcontextprotocol/inspector`, Streamable HTTP, bearer header): `tools/list`, `get_context`, `list_tasks`. Revoke it and confirm the next call returns `401`.
7. Generate the token Muse will use, paste the setup message from Settings into Muse, and give it the token through Muse's secure credential prompt. Ask Muse "what's due this week in Gust?". Test write tools with a Read & write token on a throwaway group first.

Verification queries (runtime or admin connection):

```sql
SELECT version_num FROM alembic_version;                 -- 0020_mcp_agent_access
SELECT relname, relrowsecurity, relforcerowsecurity
  FROM pg_class WHERE relname IN ('mcp_access_tokens', 'mcp_audit_events');   -- both t, t
SELECT policyname, cmd FROM pg_policies
 WHERE tablename IN ('mcp_access_tokens', 'mcp_audit_events');
-- mcp_access_tokens_actor_rls ALL, mcp_access_tokens_token_lookup SELECT, mcp_audit_events_actor_rls ALL
SELECT grantee, table_name, string_agg(privilege_type, ',' ORDER BY privilege_type)
  FROM information_schema.role_table_grants
 WHERE table_name IN ('mcp_access_tokens', 'mcp_audit_events')
 GROUP BY 1, 2;
-- gust_app_runtime: INSERT,SELECT,UPDATE on tokens; DELETE,INSERT,SELECT on audit; no anon/authenticated rows
-- Production's default privileges also grant gust_app_runtime DELETE on tokens and UPDATE on audit;
-- revoke them: REVOKE DELETE ON public.mcp_access_tokens FROM gust_app_runtime;
--             REVOKE UPDATE ON public.mcp_audit_events FROM gust_app_runtime;  (done 2026-11-07)
SELECT count(*) FROM users WHERE mcp_enabled;            -- 0 right after the migration
```

`scripts/prod/check-postgres-rls.py` now includes both tables and fails unless the token-lookup policy exists as `SELECT` only.

### Kill switches (fastest first)

1. One token leaked: revoke it in Settings. It fails on its next request.
2. One user: turn agent access off in Settings, which revokes all of that user's tokens.
3. Everyone, emergency SQL: `UPDATE mcp_access_tokens SET revoked_at = now() WHERE revoked_at IS NULL;`
4. Server-wide: set `MCP_SERVER_ENABLED=false` in Railway. The backend redeploys and `/mcp` returns 404.
5. Code rollback: redeploy the previous backend deployment. `0020` is additive, so older code runs against it. Do not downgrade the migration in production; its `downgrade()` is a deliberate no-op that keeps token and audit rows.

Monitoring: Railway logs carry `mcp_tool_called` (tool, token ID, outcome, error code, duration), `mcp_auth_failed` (reason: `malformed`, `unknown`, `revoked`, `expired`, `not_allowlisted`, `disabled`), `mcp_tool_failed`, and `mcp_audit_failed`. None of them contain tokens, titles, descriptions or arguments. `request_completed` covers `/mcp` latency.

## Revision 0019 (Notification Preferences and Pushover Reminders)

Deploy `0019_pushover_reminders` before enabling Pushover delivery. It creates default notification-preference rows for every user, adds `reminder_date`, retry scheduling, and digest channel idempotency without converting legacy exact-time values. Configure provider and Fernet secrets on the backend first, keep `PUSHOVER_NOTIFICATIONS_ENABLED=false` through callback/test validation, then deploy the five-minute task cron. Disable the feature flag and task cron to roll back delivery safely; email digests remain independent.

Before enabling the feature flag or task cron, verify the migration completed with these read-only checks; each must return zero rows (or count `0`):

```sql
SELECT count(*) FROM users u
LEFT JOIN notification_preferences p ON p.user_id = u.id
WHERE p.user_id IS NULL;

SELECT count(*) FROM reminders WHERE next_attempt_at IS NULL;

SELECT user_id, digest_type, period_start_date, period_end_date, channel, count(*)
FROM digest_dispatches
GROUP BY user_id, digest_type, period_start_date, period_end_date, channel
HAVING count(*) > 1;
```

That revision establishes:

- `digest_dispatches` table for per-user/per-period digest idempotency and outcomes
- one-time cancellation of legacy `reminders` rows in `pending`/`claimed` states
- the migration floor required by split daily/weekly Railway digest cron services

Deployment implication:

- environments must apply `0008_digest_dispatches` before running digest-mode backend jobs, because startup revision checks now require that revision by default

## Phase 9 Revision (Task Descriptions)

Phase 9 introduces `0009_task_descriptions` as the required application revision.

That revision establishes:

- nullable `tasks.description` for first-class saved-task context
- nullable `extracted_tasks.description` so staged extraction output can preserve short context before approval

Deployment implication:

- environments must apply `0009_task_descriptions` before running the backend that reads or writes task descriptions, because startup revision checks now require that revision by default

## Phase 10 Revision (Postgres RLS Enforcement)

Phase 10 introduces `0010_enable_postgres_rls` as the required application revision.

That revision establishes:

- Postgres row-level security enabled and forced on all user-owned application tables
- one actor policy per protected table keyed off `app.current_user_id` or `app.internal_job`
- the migration floor required by backend transactions that now set explicit Postgres actor context

Deployment implication:

- environments must apply `0010_enable_postgres_rls` before running the backend that sets transaction-scoped DB actor context
- the normal backend runtime role must not have `BYPASSRLS`, or the policies will not provide protection

## Phase 11 Revision (Security Hardening Counters)

Phase 11 introduces `0011_rate_limit_counters` as the required application revision.

That revision establishes:

- `rate_limit_counters` for shared fixed-window abuse counters keyed by scope, subject, and window
- the migration floor required by backend request rate limiting on auth, capture, and general API routes
- bounded cleanup support through `rate_limit_counters.expires_at`

Deployment implication:

- environments must apply `0011_rate_limit_counters` before running the backend that enforces request throttling, because startup revision checks now require that revision by default

## Phase 12 Revision (Backend-Only Table Grants)

Phase 12 introduces `0012_harden_backend_table_grants` as the required application revision.

That revision establishes:

- `public.rate_limit_counters` revoked from hosted `anon` and `authenticated` roles
- explicit read/write grants on `public.rate_limit_counters` only for the backend runtime role
- the migration floor required to keep backend-only operational tables out of end-user Supabase API reach

Deployment implication:

- environments must apply `0012_harden_backend_table_grants` before running the backend, because startup revision checks now require that revision by default
- hosted Supabase environments must also apply the paired `supabase/` grant-hardening migration for `public.allowed_users`

## Phase 13 Revision (Yearly Recurrence)

Phase 13 introduces `0013_add_yearly_recurrence` as the required application revision.

That revision establishes:

- `tasks.recurrence_month` and `extracted_tasks.recurrence_month`
- yearly recurrence support in task normalization, extraction, editing, and completion flows
- the migration floor required by backend/frontend code that reads or writes yearly recurrence values

Deployment implication:

- environments must apply `0013_add_yearly_recurrence` before running the backend or frontend that understands yearly recurrence

## Phase 14 Revision (Task List Pagination Index)

Phase 14 introduces `0014_task_list_index` as the required application revision.

That revision establishes:

- the composite partial task-list pagination index on `tasks(user_id, status, created_at DESC, id DESC) WHERE deleted_at IS NULL`
- the migration floor required by the optimized task-list query path

Deployment implication:

- environments must apply `0014_task_list_index` before relying on the optimized task-list pagination path in production

## Phase 15 Revision (Completed Task Analytics Index)

Phase 15 introduces `0015_completed_tasks_index` as the required application revision.

That revision establishes:

- the composite partial completed-task analytics index on `tasks(user_id, status, completed_at DESC, id DESC) WHERE deleted_at IS NULL AND completed_at IS NOT NULL`
- the migration floor required by date-bounded completed-task list queries used by desktop dashboard analytics

Deployment implication:

- environments must apply `0015_completed_tasks_index` before relying on the optimized completed-task analytics range path in production

## Phase 16 Revision (Relational RLS Hardening)

Phase 16 introduces `0016_harden_rls_relationships` as the required application revision.

That revision establishes:

- enabled and forced RLS on every user-owned application table
- actor policies that verify both the row's `user_id` and ownership of referenced parent rows for tasks, subtasks, reminders, and staged extracted tasks
- bounded rate-limit counter keys and nonnegative counts
- positive fixed-window durations while preserving the intentional zero-duration sentinel used only by `action_lock:*` rows

Deployment implication:

- apply `0016_harden_rls_relationships` with the privileged migration connection before deploying the backend that requires revision 0016
- the migration sets a five-second lock timeout, takes a fixed-order write-blocking lock across relationship tables to make the preflight race-free, and replaces policies under short table locks; deploy during a low-traffic window and keep a recoverable backup available
- the migration performs no data rewrite or backfill, and fails closed if it finds a historical cross-owner parent relationship
- counter checks are added `NOT VALID` and then validated under PostgreSQL's weaker validation lock; the migration still fails closed if existing counter rows violate them
- run the documented relationship and counter preflight queries before deployment so a validation failure is discovered before the maintenance window
- after deployment, run the RLS verification script with the least-privilege runtime connection and exercise authenticated capture/task flows plus both internal digest modes

Phase 17 introduces `0017_harden_alembic_metadata` as the required application revision.

- remove Supabase-created end-user grants and policies from `public.alembic_version`
- retain `SELECT` only for `gust_app_runtime`, protected by a role-specific RLS policy, so the startup revision guard can see exactly one row
- reserve all revision writes for the privileged migration role
- run the production RLS verifier after migration; it now fails if the runtime role cannot see one revision row or if `anon` / `authenticated` retain access

## Rollout Order

For environments with existing deployments, use this order:

1. Confirm the target revision and review migration risk.
2. Confirm the production runtime role does not have `BYPASSRLS`.
3. Take or verify the availability of a recoverable database backup.
4. Apply database migrations.
5. Verify migration success and required invariants.
6. Deploy backend services that depend on the new schema and new request-security settings.
7. Verify backend health, startup migration-level checks, and edge-facing request protections.
8. Deploy frontend changes that depend on the backend behavior.
9. Verify the user-visible flow and background job behavior.

Provider configuration changes (no schema impact) follow the same backend-before-frontend order, with
the provider secrets set first:

- Voxtral Mini Transcribe 3 + Claude Haiku 5.5 cutover (latency work, both via OpenRouter): no new secret is needed; the existing `OPENROUTER_API_KEY` serves transcription and extraction. Optional overrides: `TRANSCRIPTION_MODEL` (default `mistralai/voxtral-mini-transcribe-3-0`), `EXTRACTION_MODEL` (default `anthropic/claude-haiku-5.5`), `EXTRACTION_PROVIDER_ORDER` (default `anthropic`), `TRANSCRIPTION_TIMEOUT_SECONDS` (default 20), `EXTRACTION_TIMEOUT_SECONDS` (default 10). Remove a stale `OPENROUTER_EXTRACTION_MODEL=google/gemini-3.8-flash` override first; it is now ignored, but delete it to avoid confusion. Also remove the ignored `ASSEMBLYAI_API_KEY`. The frontend change (reading `extracted_tasks` from capture responses) is backward compatible with the old backend; deploy backend first per the standard order.
- Earlier AssemblyAI cutover (2026-10-06, superseded): set `ASSEMBLYAI_API_KEY` before deploying; legacy `MISTRAL_*` variables were ignored at the time.

Why this order:

- the backend must not start against an unknown or older schema
- the frontend must not assume routes or contracts not yet available in the backend

## Production Service Mapping

Current production deployment contract:

- frontend Railway service deploys from `frontend/` using `frontend/railway.json`
- backend Railway service deploys from `backend/` using `backend/railway.json`
- daily digest Railway cron deploys from `deploy/digest-daily-cron/`
- weekly digest Railway cron deploys from `deploy/digest-weekly-cron/`
- Supabase keep-alive Railway cron deploys from `deploy/db-keepalive/` (manual `railway up deploy/db-keepalive --path-as-root --service db-keepalive`; not in the default deploy list). It reads `DATABASE_URL` from the backend service and runs `select now()` every six hours so the Free Plan project is not paused for inactivity. Do not remove it while the project is on the Free Plan, and check it still logs `db-keepalive ok` after any database credential or pooler change.
- public domains are:
  - `https://gustapp.ca`
  - `https://api.gustapp.ca`
  - `https://auth.gustapp.ca`
- the MCP endpoint `https://api.gustapp.ca/mcp` (and `/.well-known/oauth-protected-resource/mcp`) is served by the backend service itself, behind `MCP_SERVER_ENABLED`; there is no separate MCP service, domain or cron. Audit retention runs inside the existing daily and weekly digest jobs.

Production database ownership rules:

- hosted Supabase project provisioning and config are managed through the Supabase CLI
- application schema changes are applied through Alembic only
- Supabase Auth hook assets such as `public.allowed_users` and `public.before_user_created_allowlist(jsonb)` are versioned under `supabase/` and applied through the Supabase project workflow, not Alembic
- hosted `anon` and `authenticated` roles must not retain table privileges on `public.allowed_users` or `public.rate_limit_counters`
- hosted `anon`, `authenticated`, and `service_role` roles must not retain table privileges on `public.alembic_version`
- the backend runtime role must retain only `SELECT` on `public.allowed_users`, because sign-in and session-refresh auth checks read that table directly
- the backend runtime role may retain only `SELECT`, `INSERT`, `UPDATE`, and `DELETE` on `public.rate_limit_counters`
- the backend runtime role must retain only `SELECT` on `public.alembic_version` for startup revision verification
- the backend runtime role may retain only `SELECT`, `INSERT`, `UPDATE` on `public.mcp_access_tokens` and `SELECT`, `INSERT`, `DELETE` on `public.mcp_audit_events`
- do not use `supabase db push` for the application schema
- backend deploys are expected to run `alembic upgrade head` before startup and then pass the startup revision check
- backend predeploy/start commands must invoke `/app/.venv/bin/alembic` and `/app/.venv/bin/uvicorn` explicitly (or otherwise preserve the image virtual-environment path); do not use a login shell that resets the Docker image `PATH`
- the Railway CLI fallback must upload the repository root for backend/frontend because those services already configure `/backend` and `/frontend` root directories; only standalone digest build directories use `--path-as-root`
- Railway production deploys must provide `MIGRATION_DATABASE_URL` as a privileged migration/admin connection, while `DATABASE_URL` remains the least-privilege runtime connection used by the app after startup
- run `python scripts/prod/check-postgres-rls.py --database-url "$DATABASE_URL"` against the production runtime connection string before and after rollout
- if the runtime role reports `rolbypassrls=true`, switch the app to a non-bypass runtime role and reserve the privileged/admin connection for migrations only
- once the runtime role is a least-privilege non-bypass role, do not rely on that runtime `DATABASE_URL` for future DDL-bearing migrations; use `MIGRATION_DATABASE_URL` or another privileged migration-only connection path for Alembic
- backend deploy config must carry the trusted-host list, allowed frontend/backend origins, and any explicit rate-limit overrides expected for the environment
- Railway deployments with trusted-host enforcement must allow the exact probe hostname `healthcheck.railway.app`; public traffic remains restricted to configured Gust/Railway domains

Allowlist administration:

- add an email with `insert into public.allowed_users (email) values ('new@example.com');`
- remove an email with `delete from public.allowed_users where email = 'old@example.com';`
- the allowlist trigger normalizes `email` to lowercase trimmed text before storage

## Post-Deploy Verification

After an AI provider configuration change (for example the Voxtral 3 + Claude Haiku 5.5 cutover):

- Record a short voice capture and confirm a transcript returns, staged tasks appear without a second loading state, and new `captures` rows report `transcription_provider = 'openrouter'`.
- In backend logs, confirm `extraction_completed` events show `model = anthropic/claude-haiku-5.5`, `stop_reason = end_turn`, and non-zero `cache_read_input_tokens` on a second capture made within five minutes of the first.
- Check the `request_completed` `server_timing` for `POST /captures/voice`: `capture.transcription` and `capture.extraction` should each be well under the AssemblyAI/Gemini baseline (3.4 s and 5.4 s on 2026-10-24).
- Submit a text capture and confirm tasks are extracted.

Minimum verification after applying schema-affecting changes:

- Alembic reports the expected head revision.
- Production Railway backend deploys fail closed if `APP_ENV=production` and `MIGRATION_DATABASE_URL` is missing.
- The required revision configured for the backend matches `0017_harden_alembic_metadata` or the current deployed head.
- Backend startup revision check passes.
- `scripts/prod/check-postgres-rls.py` passes against the runtime `DATABASE_URL`.
- The current Postgres runtime role reports `rolbypassrls = false`.
- `users`, `groups`, `captures`, `tasks`, `subtasks`, `reminders`, `extracted_tasks`, `digest_dispatches`, `mcp_access_tokens`, and `mcp_audit_events` all report both `row_security = true` and `force_row_security = true`.
- `users.timezone` exists and accepts valid IANA timezone data.
- Each sampled user has exactly one Inbox group with `system_key = 'inbox'`.
- No task row has a null `group_id`.
- `tasks.reminder_at` exists and remains nullable for legacy rows without reminders.
- `tasks.description` exists and remains nullable for legacy rows.
- `extracted_tasks.description` exists and remains nullable for legacy rows.
- Group names are unique per user.
- Digest dispatch uniqueness and idempotency constraints exist:
  - one `digest_dispatches` row per `user + digest_type + period`
  - unique `digest_dispatches.idempotency_key`
- Legacy reminder rows in `pending` or `claimed` were cancelled during migration.
- Capture retention fields exist and new rows receive an `expires_at` value.
- `tasks.capture_id` supports capture cleanup without orphaning tasks.
- `public.allowed_users` exists and contains the intended private-access email set.
- the backend runtime role can `SELECT` from `public.allowed_users` and hosted `anon` / `authenticated` roles cannot.
- the Supabase `before_user_created` hook is enabled and points to `public.before_user_created_allowlist`.
- an allowlisted email with an admin-created Supabase password user can sign in through `POST /auth/session/login`.
- creating a Supabase user for a non-allowlisted email is rejected before `auth.users` insertion.
- a wrong password returns `401 auth_invalid_credentials` and sets no session cookies.
- a previously-created but now-removed email cannot restore a backend session and is redirected or returned as `auth_email_not_allowed`.
- `rate_limit_counters` exists with the composite primary key and `expires_at` cleanup index.
- `rate_limit_counters` rejects empty/oversized keys, negative counts, and nonpositive windows except for the explicit `action_lock:*` zero-duration sentinel.
- hosted `anon` / `authenticated` roles cannot read or mutate `public.rate_limit_counters`.
- `POST /auth/session/login` rejects a missing or foreign `Origin` / `Referer` with `403 origin_invalid`.
- `/auth/session/google/start` and `/auth/session/callback` return `404`.
- Unsafe cookie-authenticated methods reject requests with missing or foreign `Origin` / `Referer`.
- Trusted host enforcement accepts the deployed frontend/backend hosts and rejects unexpected `Host` headers.
- Auth/session and authenticated JSON responses emit `Cache-Control: no-store` plus the committed security headers.

For capture/extraction releases, also verify:

- `POST /captures/text`, `POST /captures/voice`, and `POST /captures/{capture_id}/submit` succeed against the deployed schema
- failed transcription or extraction attempts leave capture rows in explicit failure states without creating partial task writes
- repeated capture/auth requests eventually return `429 rate_limit_exceeded` with `Retry-After` and `X-RateLimit-*` headers
- lock contention on duplicate in-flight capture work returns `429 rate_limit_exceeded` instead of running concurrent expensive provider calls
- oversized text captures, control-character payloads, oversize audio uploads, and disallowed audio MIME types are rejected cleanly

For digest-related releases, also verify:

- the internal digest route rejects missing or invalid shared-secret auth
- `POST /internal/reminders/run?mode=daily` succeeds with shared-secret auth
- `POST /internal/reminders/run?mode=weekly` succeeds with shared-secret auth
- digest summary response returns mode-specific counters (`users_processed`, `sent`, `skipped_empty`, `failed`, `captures_deleted`, `mcp_audit_events_deleted`)
- digest dispatch rows store provider message IDs for `sent` rows and `skipped_empty` status for empty periods
- expired captures are deleted in bounded batches and task rows survive with `capture_id = null`

For MCP agent-access releases, also verify:

- with `MCP_SERVER_ENABLED=false`, `POST /mcp` returns 404 and `GET /settings/agent-access` returns `available=false`
- with it on, unauthenticated `POST /mcp` returns 401 with an https `resource_metadata` URL, a browser `Origin` gets 403, and `api.gustapp.ca` never gets 421
- a read-only token gets a "read-only" tool error from any write tool, and an audit row with `outcome = 'denied'`
- revoking a token, turning access off, or removing the email from `allowed_users` makes the next call return 401
- one user's token gets "not found" for another user's task and group IDs

For RLS-related releases, also verify:

- authenticated session routes still bootstrap and refresh the local user row and Inbox group
- authenticated task/group/capture/staging routes still succeed for the signed-in user
- digest/cleanup jobs still succeed through the internal-job context path
- a direct runtime-role query without actor context does not return user-owned rows from protected tables
- direct inserts/updates cannot attach a current user's task, subtask, reminder, or staged extracted task to another user's parent row

## Railway Cron DST Maintenance

Digest schedules are interpreted in Eastern time but Railway cron expressions are UTC-based.

Required active schedules:

- Standard time (EST):
  - daily digest run: `13:30 UTC` (8:30 AM EST)
  - weekly digest run: Sunday `14:00 UTC` (9:00 AM EST)
- Daylight time (EDT):
  - daily digest run: `12:30 UTC` (8:30 AM EDT)
  - weekly digest run: Sunday `13:00 UTC` (9:00 AM EDT)

Runbook procedure at DST boundary:

1. Confirm Eastern offset transition date for the current year.
2. Update both Railway cron service schedules (`digest-daily-cron`, `digest-weekly-cron`) to the matching UTC times above.
3. Trigger a manual dry run against `POST /internal/reminders/run?mode=daily` and `mode=weekly` with shared-secret auth.
4. Confirm job logs show expected mode and non-error completion.
5. Confirm one test user generates either `sent` or `skipped_empty` in `digest_dispatches` for the expected Eastern period.

## iOS Capture Receipts, AI Settings, and Apple Push (`0021_ios_capture_delivery`)

Revision `0021_ios_capture_delivery` (revising `0020_mcp_agent_access`) is additive and compatible with running web/Pushover clients while Apple Developer enrollment and iPhone verification are pending.

Schema changes:

- `captures`: adds nullable `client_capture_id`, `payload_fingerprint`, `ai_selection`, non-null `processing_finished` (`false` default), and unique index `uq_captures_owner_client_id (user_id, client_capture_id)`.
- `digest_dispatches`: adds nullable `retry_payload` JSON column for idempotent email retries without regenerating AI summaries.
- `ai_preferences`: new user-scoped table with forced RLS policy `ai_preferences_actor_rls` (`app.current_user_id` only).
- `apple_installations`: new user-scoped table with forced RLS policy `apple_installations_actor_rls` (`app.current_user_id` or `app.internal_job`).
- Both new tables revoke privileges from `PUBLIC`, `anon`, and `authenticated` and grant `SELECT, INSERT, UPDATE, DELETE` to `gust_app_runtime`.

New environment variables (all fail closed when unset):

- `ELEVENLABS_API_KEY` (optional; enables the direct ElevenLabs Scribe v3 dictation choice in Settings → AI & Voice)
- `ENABLE_MUSE_EXTRACTION` (default `false`; gates Muse Ember 1.1 extraction option)
- `APNS_TEAM_ID`, `APNS_KEY_ID`, `APNS_PRIVATE_KEY`, `APNS_TOKEN_ENCRYPTION_KEY`, `APNS_TOPIC` (default `ca.gustapp.ios`; required on `backend` and `task-reminder-cron` before connecting an iPhone for Apple push alerts)
- `COMBINED_WORKER_ENABLED` (default `false`; keep `false` until the signed iPhone build is verified, then set `true` on `backend` and `task-reminder-cron` atomically while pausing `digest-daily-cron` and `digest-weekly-cron` so `POST /internal/reminders/run` returns `410` and the single 5-minute worker owns APNs, email digests, and retention)

Rollout and verification order:

1. Take a fresh Supabase backup before deploying `0021_ios_capture_delivery`.
2. Deploy `backend` (which runs `alembic upgrade head` through `0021_ios_capture_delivery` with `SET LOCAL lock_timeout = '5s'`) and `task-reminder-cron` with `COMBINED_WORKER_ENABLED=false`.
3. Immediately update Railway's `REQUIRED_ALEMBIC_REVISION` to `0021_ios_capture_delivery` on `backend` (and ensure `OPENROUTER_API_KEY` is present on `task-reminder-cron` before enabling the combined worker).
4. Run `python scripts/prod/check-postgres-rls.py --database-url "$DATABASE_URL"` and confirm `notification_preferences`, `ai_preferences`, and `apple_installations` pass forced RLS, actor-policy, and `anon`/`authenticated` privilege-revoke verification.
5. After Apple Developer enrollment and signed iPhone verification (lock-screen recording + real APNs test alert), enable `COMBINED_WORKER_ENABLED=true`, disable `digest-daily-cron` and `digest-weekly-cron`, and observe one daily brief and one Sunday weekly summary before deleting retired services.

Rollback:

- While `COMBINED_WORKER_ENABLED=false`, old cron services and Pushover remain unaffected. To roll back after cutover, pause `task-reminder-cron`, set `COMBINED_WORKER_ENABLED=false`, reconcile `digest_dispatches` and pending `reminders`, and re-enable the legacy cron services before dropping any APNs credentials.

## Voice Settings and Transcription Usage (`0022_voice_settings`)

Revision `0022_voice_settings` (revising `0021_ios_capture_delivery`) is additive. Every new column is nullable with no default, so there is no table rewrite and no backfill, and the previous backend ignores them.

Schema changes:

- `ai_preferences`: adds `voice_settings` (existing forced RLS policy applies unchanged)
- `captures`: adds `transcription_model`, `transcription_fallback_reason`, `transcription_request_count`, `transcription_cost_usd`, and `audio_duration_ms`

New environment variable:

- `LOCAL_SPEECH_ENABLED` (default `false`; shows the on-device speech choices)

Rollout order:

1. Take a fresh Supabase backup.
2. Deploy `backend` and `task-reminder-cron` with `LOCAL_SPEECH_ENABLED` unset. The backend runs `alembic upgrade head`.
3. Set `REQUIRED_ALEMBIC_REVISION=0022_voice_settings` wherever Railway pins it.
4. Run `python scripts/prod/check-postgres-rls.py --database-url "$DATABASE_URL"`.
5. Record one capture with the current iPhone app. The row should show `transcription_provider = 'elevenlabs'`, `transcription_model = 'scribe_v3'`, `transcription_request_count = 1`, and a duration. Personalized vocabulary is on by default, so group names go to ElevenLabs from this deploy onward. The owner can switch it off once the new app is installed.
6. Ship the new iPhone build, check cloud capture and the lock-screen upload, then set `LOCAL_SPEECH_ENABLED=true` on `backend` and test each engine in airplane mode.

Rollback:

- Set `LOCAL_SPEECH_ENABLED=false` first. Local drafts stay on the device and can still be sent as text by the installed app. No setting here uploads their audio.
- Keep the `0022` backend running while any new iPhone build has unsent local drafts. An older backend ignores `local_engine`, so it accepts the text but records it as a typed capture.
- To roll back backend code, deploy a revert that **keeps** `backend/alembic/versions/0022_voice_settings.py` and `REQUIRED_ALEMBIC_REVISION=0022_voice_settings`. Do not redeploy the previous image as it is: its pre-deploy `alembic upgrade head` cannot find revision `0022` and stops the deploy. The current deployment keeps serving if that happens.
- Do not run the downgrade. It keeps the added columns on purpose, so running the upgrade again afterwards would fail on columns that already exist.

## Pushover Credential Key Rotation

`notification_preferences.pushover_user_key_encrypted` is Fernet-encrypted with `PUSHOVER_CREDENTIAL_ENCRYPTION_KEY`. Swapping that key directly makes every stored user key undecryptable, so rotate in three steps. There is no schema change.

1. Generate a new key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`). On the backend service, set `PUSHOVER_PREVIOUS_CREDENTIAL_ENCRYPTION_KEYS` to the old key (comma-separated if several), then set `PUSHOVER_CREDENTIAL_ENCRYPTION_KEY` to the new key, and deploy. The backend now encrypts with the new key and decrypts with either.
2. From the deployed backend container (`railway ssh --service backend`), run `python -m app.ops.rotate_pushover_credentials` for a dry run, then `python -m app.ops.rotate_pushover_credentials --apply`. The command runs in one transaction under the internal-job database actor, prints counts only, and writes nothing if any row cannot be decrypted by a configured key (it lists those user IDs and exits non-zero).
3. Re-run the dry run and confirm `would_rotate=0`, then delete `PUSHOVER_PREVIOUS_CREDENTIAL_ENCRYPTION_KEYS` and redeploy. Send a Pushover test notification from Settings to verify.

Rollback: before step 3, restoring the old key as `PUSHOVER_CREDENTIAL_ENCRYPTION_KEY` with the new key in `PUSHOVER_PREVIOUS_CREDENTIAL_ENCRYPTION_KEYS` keeps all rows readable.

## Auth Cutover (Google OAuth to Email + Password)

There is no schema change. Gust user rows are keyed by the Supabase `auth.users.id`, so every existing user must keep the same Supabase user. Never delete and recreate a user to switch them to a password: the new UUID would orphan their tasks, groups, and captures.

1. Before deploying, give every existing allowlisted user a password on their **existing** Supabase user. A Google-created user has no password, so set one with the Supabase Admin API using the service-role key from an admin machine (`PUT {SUPABASE_URL}/auth/v1/admin/users/{user_id}` with `{"password": "..."}`), and share it with the user out of band. For a brand-new user, insert the email into `public.allowed_users` first (the `before_user_created` hook rejects anyone else), then create the user in the dashboard with **Auto Confirm User** checked.
2. Deploy the backend and frontend together. The new frontend posts to `POST /auth/session/login`; the old frontend's Google button points to `/auth/session/google/start`, which now returns `404`. Existing session cookies keep working because access/refresh tokens are still Supabase tokens.
3. After verifying password sign-in in production, disable the Google provider and public sign-ups in the hosted Supabase project (dashboard, or `supabase config push` from the updated `supabase/config.toml`). Remove `https://api.gustapp.ca/auth/session/callback` from the redirect allowlist.

Verify: sign in with a known-good password, see a wrong password return the generic error, and see that a non-allowlisted user with a valid password is refused.

Rollback: redeploy the previous backend and frontend, and re-enable the Google provider if step 3 already ran. Passwords set in step 1 are harmless to leave in place.

## Rollback Guidance

Default rollback stance:

- roll forward when possible
- do not assume down migrations are safe for destructive changes on populated data

Safe rollback categories:

- additive indexes
- additive nullable columns not yet consumed
- non-destructive metadata corrections

High-risk rollback categories requiring explicit recovery planning:

- dropped columns or tables
- type narrowing
- uniqueness enforcement on dirty historical data
- digest or recurrence contract rewrites that can duplicate or orphan lifecycle rows

When rollback is necessary:

1. Stop or pause background workers that may mutate affected tables.
2. Assess whether application traffic must be paused.
3. Restore from backup or apply a tested down migration only if proven safe.
4. Re-run post-deploy verification checks before reopening traffic.

## Data Backfills and Compatibility

- Backfills must be idempotent and restart-safe.
- Backfills should operate in bounded batches.
- If a release depends on both schema changes and code changes, preserve compatibility for the rollout window:
  - schema first
  - code second
- Avoid requiring the frontend to coordinate with partially migrated database states.

## CI and Pre-Deploy Checks

Before merge or deploy:

- backend tests pass
- migration files load without import errors
- Alembic can resolve `head`
- startup revision check tests pass
- documentation updates are present for any schema or rollout contract change

## Railway Deploy Automation Fallback

If Railway-native repo auto-deploy is not linked for the production services, use the repo-owned fallback automation:

- manual operator path: `scripts/prod/deploy-railway-prod.sh`
- GitHub Actions path: `.github/workflows/railway-prod-deploy.yml`

Fallback contract:

- the workflow runs only after the `CI` workflow completes successfully on `main`
- the GitHub Actions deploy workflow should use the `prod` environment secret `RAILWAY_TOKEN` with a Railway project token scoped to the production environment; `RAILWAY_API_TOKEN` remains a legacy fallback, and the workflow passes whichever is set to the CLI as `RAILWAY_TOKEN`, so it must also hold a project token
- Railway revoked every project and API token in its October 2026 security incident. Revoked tokens can still appear under project Settings → Tokens. If the deploy step fails at the first `railway up` with an auth error, create a new production project token, replace the GitHub secret, and re-run the workflow
- the deploy script uploads the four production services from their checked-in source directories:
  - `backend/`
  - `frontend/`
  - `deploy/digest-daily-cron/`
  - `deploy/digest-weekly-cron/`
- the frontend Railway deploy must bypass gitignore filtering during CLI upload so tracked `frontend/src/lib/*.ts` files are not omitted from the build context
- the script polls Railway deployment status for each service and verifies the live frontend and backend URLs after rollout

## Operational Ownership

- Schema contract owner: backend/application engineering
- Rollout execution owner: deployment operator for the target environment
- Final verification owner: engineer shipping the change

If ownership is unclear, stop and resolve responsibility before applying migrations in a shared environment.
