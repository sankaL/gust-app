# Gust Database Schema

**Version:** 1.11
**Last Updated:** 2026-11-07

This document is the source of truth for the Gust v1 application schema. It defines the database contract required by the product spec in [PRD-Gust.md](/Users/sankal/Documents/professional/gust-app/docs/PRD-Gust.md) and the implementation architecture in [Tech-Stack-Gust.md](/Users/sankal/Documents/professional/gust-app/docs/Tech-Stack-Gust.md).

The schema is designed to support:

- explicit per-user scoping
- a non-null Inbox group per user
- typed recurrence for v1
- idempotent digest delivery
- bounded capture retention
- backend-owned correctness independent of implicit RLS behavior
- Postgres RLS as defense in depth on user-owned tables

## Global Rules

- Every user-owned row must be scoped by `user_id`.
- Application tables use UUID primary keys unless noted otherwise.
- All timestamps are stored as `TIMESTAMPTZ` in UTC.
- All relative date resolution uses the persisted user IANA timezone.
- `group_id` is never null for tasks.
- Raw audio is never persisted in the application schema.
- Active digest delivery state is normalized into a dedicated `digest_dispatches` table.
- User-provided plain-text fields reject NUL and non-printable control characters other than carriage return, newline, and tab.
- User-facing titles and descriptions are normalized as plain text at the backend boundary; transcripts preserve line structure after control-character cleanup.
- Per-task reminder rows are the active Pushover reminder delivery queue; email remains digest-only.
- Group names must be unique per user.

## Auth Allowlist

Hosted and local Supabase Auth deployments must gate user creation through a database-backed email allowlist.

Contract:

- `public.allowed_users` is the source of truth for which emails may create or refresh a Gust auth session.
- email matching is exact after `lower(trim(email))` normalization
- Supabase `before_user_created` must call `public.before_user_created_allowlist(event jsonb)` before inserting into `auth.users`
- the backend must also consult `public.allowed_users` before bootstrapping or restoring a Gust session so removing an email takes effect on the next sign-in or refresh
- `public.allowed_users` is an auth-admin table, not a user-owned application table, and should not be exposed through the normal app API

## Postgres Row-Level Security

Hosted and local Postgres deployments must enable and force row-level security on:

- `users`
- `groups`
- `captures`
- `tasks`
- `subtasks`
- `reminders`
- `extracted_tasks`
- `digest_dispatches`
- `notification_preferences`
- `mcp_access_tokens`
- `mcp_audit_events`

Policy contract:

- authenticated request transactions set `app.current_user_id` to the authenticated Supabase user UUID
- internal digest/cleanup job transactions set `app.internal_job = true`
- `users` rows are readable/writable only when `users.id = app.current_user_id`
- all other user-owned rows are readable/writable only when `user_id = app.current_user_id`
- task policies also require the referenced group and optional capture to belong to the current actor
- subtask and reminder policies also require the referenced task to belong to the current actor
- staged extracted-task policies also require the referenced capture and group to belong to the current actor
- internal jobs may bypass per-user matching only through the explicit `app.internal_job = true` policy path
- MCP bearer-token resolution runs before the owner is known, so it uses a third actor: the transaction sets only `app.mcp_token_lookup = true`, and a `FOR SELECT` policy (`mcp_access_tokens_token_lookup`) lets that actor read `mcp_access_tokens` rows and nothing else. It cannot write any table or read any other table. Everything after the lookup runs as the token's user under `app.current_user_id`.
- `mcp_audit_events` policies also require the referenced token to belong to the same user

Application correctness must still keep explicit `user_id` filters in backend queries. RLS is defense in depth, not the only authorization boundary.

## Enumerations

Use PostgreSQL check constraints or named enums for the following value sets.

### `task_status`

- `open`
- `completed`

### `capture_status`

- `pending_transcription`
- `transcription_failed`
- `ready_for_review`
- `submitted`
- `extraction_failed`
- `completed`

### `reminder_status`

- `pending`
- `claimed`
- `sent`
- `cancelled`
- `failed`

### `digest_type`

- `daily`
- `weekly`

### `digest_dispatch_status`

- `sent`
- `failed`
- `skipped_empty`

### `recurrence_frequency`

- `daily`
- `weekly`
- `monthly`
- `yearly`

## Tables

### `users`

Application user profile keyed by the Supabase auth user ID.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. Must match the Supabase auth user UUID. |
| `email` | `text` | No | Latest resolved user email for operational use. |
| `display_name` | `text` | Yes | Optional user-facing name. |
| `timezone` | `text` | No | IANA timezone, for example `America/Toronto`. |
| `mcp_enabled` | `boolean` | No | Default `false`. Per-user switch for agent access over MCP. Turning it off revokes every token. |
| `mcp_enabled_at` | `timestamptz` | Yes | Last time agent access was turned on. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- `timezone` must store an IANA timezone identifier, validated by the backend.
- `email` should be unique if persisted for lookup, but `id` remains the only trusted identity key.
- A user row must exist before any group, task, capture, or reminder rows are created.

### `allowed_users`

Application auth allowlist table for private-access gating. Alembic ensures the table
exists in every application database; hosted Supabase migrations separately attach the
Supabase Auth hook and harden provider-specific grants.

| Column | Type | Null | Notes |
|---|---|---|---|
| `email` | `text` | No | Primary key. Stored normalized as lowercase trimmed email. |
| `created_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- `email` is the exact allowlist key after normalization.
- New rows must be safe to add or remove without backend/frontend code changes.
- Reads are limited to Supabase auth-hook execution and backend auth/session enforcement.
- Hosted `anon` and `authenticated` roles must not have table privileges on `public.allowed_users`.
- The backend runtime role is `SELECT`-only on `public.allowed_users`.

### `groups`

Task group container, including the required system Inbox.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. |
| `user_id` | `uuid` | No | Foreign key to `users.id`. |
| `name` | `text` | No | User-visible name. Unique per user. Plain text, max 200 chars after normalization. |
| `description` | `text` | Yes | Optional AI-routing hint. Plain text, max 500 chars after normalization. |
| `is_system` | `boolean` | No | `true` only for system-managed groups. |
| `system_key` | `text` | Yes | Reserved identifier for system groups. `inbox` for the Inbox group. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Unique constraint on `(`user_id`, lower(name))`.
- Partial unique constraint on `(`user_id`, `system_key`)` where `system_key` is not null.
- Each user must have exactly one Inbox group with:
  - `is_system = true`
  - `system_key = 'inbox'`
- Inbox cannot be deleted or renamed in v1.

### `tasks`

Primary task record for open and completed tasks.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. |
| `user_id` | `uuid` | No | Foreign key to `users.id`. |
| `group_id` | `uuid` | No | Foreign key to `groups.id`. Never null. |
| `capture_id` | `uuid` | Yes | Foreign key to `captures.id` when task originated from a capture. Uses `ON DELETE SET NULL` so bounded capture cleanup does not delete long-lived tasks. |
| `series_id` | `uuid` | Yes | Stable recurrence-series identifier shared by occurrences. Null for non-recurring tasks and actively maintained when recurrence is added, edited, or removed. |
| `title` | `text` | No | Non-empty task title. Plain text, max 200 chars after normalization. |
| `description` | `text` | Yes | Optional short plain-text context for the task. Not a rich-notes field. Max 2,000 chars after normalization. |
| `status` | `task_status` | No | `open` or `completed`. |
| `needs_review` | `boolean` | No | Defaults to `false`. |
| `due_date` | `date` | Yes | Optional due date in the user's calendar context. |
| `reminder_at` | `timestamptz` | Yes | Optional reminder metadata timestamp captured from extraction or task editing. |
| `reminder_date` | `date` | Yes | Date-only reminder metadata; mutually exclusive with `reminder_at`. |
| `reminder_offset_minutes` | `integer` | Yes | Relative offset from the due date/time for inherited recurrence reminders. |
| `recurrence_frequency` | `recurrence_frequency` | Yes | Null when not recurring. |
| `recurrence_interval` | `integer` | Yes | Reserved for v1 default `1`; must be `1` in v1. |
| `recurrence_weekday` | `smallint` | Yes | `0-6` for Sunday-Saturday. Required for weekly recurrence. |
| `recurrence_day_of_month` | `smallint` | Yes | `1-31`. Required for monthly recurrence. |
| `recurrence_month` | `smallint` | Yes | `1-12`. Required for yearly recurrence. |
| `completed_at` | `timestamptz` | Yes | Set when completed. |
| `deleted_at` | `timestamptz` | Yes | Soft-delete marker adopted in v1 for swipe-delete undo and operational safety. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Foreign key ownership must align by user in application logic and migration-time integrity checks.
- `title` must not be blank after trimming.
- `description` is optional plain text and may be null when the title already captures the task fully.
- `completed_at` is required when `status = 'completed'` and must be null when `status = 'open'`.
- `reminder_at` and `reminder_date` are mutually exclusive. Only recurring task reminders require a due date.
- Clearing a due date preserves a non-recurring reminder but clears recurrence when recurrence requires a due date.
- Recurrence columns are all null for non-recurring tasks.
- Recurring task rules:
  - `recurrence_frequency = 'daily'` requires no weekday or day-of-month.
  - `recurrence_frequency = 'weekly'` requires `recurrence_weekday`.
  - `recurrence_frequency = 'monthly'` requires `recurrence_day_of_month`.
  - `recurrence_frequency = 'yearly'` requires both `recurrence_month` and `recurrence_day_of_month`.
  - `recurrence_interval` is fixed to `1` in v1.
- Recurring completion generation is completion-based in the user's timezone:
  - daily generates the next local calendar day
  - weekly generates the next matching configured weekday after completion
  - monthly generates the next month on the completion day-of-month, clamped to month end, and persists that new day on the generated occurrence
- Generated recurring occurrences may clear `reminder_at` when the inherited relative reminder would already be in the past at completion time.
- Only one future open task should exist per `series_id`.
- Moving a flagged task to a different group clears `needs_review` at the application level.

### `subtasks`

Flat checklist items attached to a parent task.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. |
| `task_id` | `uuid` | No | Foreign key to `tasks.id`. |
| `user_id` | `uuid` | No | Foreign key to `users.id`. |
| `title` | `text` | No | Non-empty subtask title. Plain text, max 200 chars after normalization. |
| `is_completed` | `boolean` | No | Defaults to `false`. |
| `completed_at` | `timestamptz` | Yes | Optional completion timestamp. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Subtasks do not nest.
- Subtasks do not carry due dates, reminders, or recurrence.
- Completing all subtasks does not auto-complete the parent task.

### `extracted_tasks`

Staging table for extracted tasks before user approval. Tasks remain here until approved or discarded.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. |
| `user_id` | `uuid` | No | Foreign key to `users.id`. |
| `capture_id` | `uuid` | No | Foreign key to `captures.id`. |
| `title` | `text` | No | Non-empty task title. Plain text, max 200 chars after normalization. |
| `description` | `text` | Yes | Optional short plain-text context extracted from the transcript. Max 2,000 chars after normalization. |
| `group_id` | `uuid` | No | Foreign key to `groups.id`. |
| `group_name` | `text` | Yes | Denormalized group name for display. |
| `due_date` | `date` | Yes | Optional due date. |
| `reminder_at` | `timestamptz` | Yes | Optional reminder timestamp. |
| `reminder_date` | `date` | Yes | Optional date-only reminder, resolved at the user's configured local reminder time. |
| `recurrence_frequency` | `text` | Yes | Null when not recurring. |
| `recurrence_weekday` | `smallint` | Yes | `0-6` for Sunday-Saturday. Required for weekly recurrence. |
| `recurrence_day_of_month` | `smallint` | Yes | `1-31`. Required for monthly recurrence. |
| `recurrence_month` | `smallint` | Yes | `1-12`. Required for yearly recurrence. |
| `top_confidence` | `float` | No | Extraction confidence score (0.0-1.0). |
| `needs_review` | `boolean` | No | `true` when confidence < 0.7. |
| `status` | `text` | No | `pending`, `approved`, or `discarded`. |
| `subtask_titles` | `jsonb` | Yes | Ordered list of subtask title strings extracted from the transcript. Null when no subtasks identified. Subtask rows are created in the `subtasks` table when the extracted task is approved. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- `status` must be one of: `pending`, `approved`, `discarded`.
- `top_confidence` must be between 0.0 and 1.0.
- `needs_review` is `true` when `top_confidence < 0.7` or when an extracted reminder falls in the past (clearing reminder fields).
- `description` is nullable and should be null when extraction does not produce meaningful extra context beyond the title.
- `subtask_titles` is a JSON array of non-empty strings; null means no subtasks were extracted.
- When an extracted task is approved, its `subtask_titles` are written as rows to the `subtasks` table linked to the new `task_id`.
- Tasks are linked to captures for traceability.
- User-scoped for security.
- At most one of `reminder_at` and `reminder_date` may be non-null.

### `captures`

Bounded-retention record of capture attempts and transcript review state.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. |
| `user_id` | `uuid` | No | Foreign key to `users.id`. |
| `input_type` | `text` | No | `voice` or `text`. |
| `status` | `capture_status` | No | Tracks transcription/extraction progress. |
| `source_text` | `text` | Yes | Original manual text capture when input type is text. Plain text, max 20,000 chars. |
| `transcript_text` | `text` | Yes | Current transcript shown for review. Plain text, max 20,000 chars. |
| `transcript_edited_text` | `text` | Yes | User-edited transcript snapshot if submitted. Plain text, max 20,000 chars. |
| `transcription_provider` | `text` | Yes | Transcription provider name, for example `openrouter` or `elevenlabs` (historical rows may contain `assemblyai` or `mistral`). On-device recordings store `apple_speech` or `tinyasr` with `input_type = 'voice'`. |
| `transcription_latency_ms` | `integer` | Yes | Optional provider latency metric. |
| `transcription_model` | `text` | Yes | Cloud model that produced the transcript. Null for typed and on-device captures. |
| `transcription_fallback_reason` | `text` | Yes | Why the backup provider was used. Only `quota_exceeded` today. |
| `transcription_request_count` | `smallint` | Yes | Paid transcription requests made for this capture (2 after a fallback). Null when none were made. |
| `transcription_cost_usd` | `double precision` | Yes | Estimated provider cost from reported duration or usage. Never an invoice amount. |
| `audio_duration_ms` | `integer` | Yes | Audio length reported by the provider. |
| `extraction_attempt_count` | `smallint` | No | Defaults to `0`. |
| `tasks_created_count` | `integer` | No | Defaults to `0`. |
| `tasks_skipped_count` | `integer` | No | Defaults to `0`. |
| `error_code` | `text` | Yes | Sanitized failure category. |
| `client_capture_id` | `uuid` | Yes | Optional client-generated capture receipt ID for idempotent iPhone capture replay. Unique per `(user_id, client_capture_id)`. |
| `payload_fingerprint` | `varchar(64)` | Yes | SHA-256 fingerprint of the recording metadata and payload; prevents mutating a capture under the same `client_capture_id`. |
| `ai_selection` | `jsonb` | Yes | Frozen snapshot of the user's `ai_preferences` selection captured at reservation time so retries keep consistent providers. |
| `processing_finished` | `boolean` | No | Defaults to `false`. Marks when iPhone extraction/staging completed so replay returns the existing review state instead of repeating paid work. |
| `expires_at` | `timestamptz` | No | Retention cutoff. Initial target is 7 days after creation. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Raw audio bytes, object storage paths, and provider payload blobs are out of scope for v1 storage.
- Voice uploads are validated before transcription: maximum body size `10 MiB`, allowlisted MIME types only, empty files rejected.
- `expires_at` must always be populated for cleanup eligibility.
- Failed extraction may retain transcript text until `expires_at` to support retry/troubleshooting.
- Logs must not duplicate full transcript text even when `captures` stores it temporarily.

### `reminders`

Legacy per-task reminder lifecycle table retained for compatibility and historical audit.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. |
| `user_id` | `uuid` | No | Foreign key to `users.id`. |
| `task_id` | `uuid` | No | Foreign key to `tasks.id`. Historically one reminder row per task occurrence. |
| `scheduled_for` | `timestamptz` | No | Historical per-item send target in UTC. |
| `next_attempt_at` | `timestamptz` | Yes | Due time for a bounded retry; defaults to `scheduled_for`. |
| `status` | `reminder_status` | No | Transactional Pushover reminder lifecycle state. |
| `idempotency_key` | `text` | No | Historical deterministic key for per-item sends. |
| `claim_token` | `uuid` | Yes | Legacy worker-claim token. |
| `claimed_at` | `timestamptz` | Yes | Legacy claim timestamp. |
| `claim_expires_at` | `timestamptz` | Yes | Legacy claim timeout marker. |
| `send_attempt_count` | `integer` | No | Historical attempt counter. |
| `last_error_code` | `text` | Yes | Historical provider/validation error code. |
| `provider_message_id` | `text` | Yes | Historical provider message identifier. |
| `sent_at` | `timestamptz` | Yes | Historical accepted-at timestamp. |
| `cancelled_at` | `timestamptz` | Yes | When legacy reminder rows were cancelled. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Unique constraint on `task_id` and `idempotency_key` remains.
- During digest cutover, legacy rows in `pending`/`claimed` are marked `cancelled` so per-item sends cannot continue.
- Task lifecycle updates cancel any existing legacy reminder row and do not create new reminder rows.

### `digest_dispatches`

Per-user digest dispatch tracker for idempotency, retry safety, and auditability.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. |
| `user_id` | `uuid` | No | Foreign key to `users.id`. |
| `digest_type` | `digest_type` | No | `daily` or `weekly`. |
| `channel` | `text` | No | `email`, `pushover`, or `apple`. |
| `period_start_date` | `date` | No | Inclusive period start date in Eastern date semantics. |
| `period_end_date` | `date` | No | Inclusive period end date in Eastern date semantics. |
| `status` | `digest_dispatch_status` | No | `sent`, `failed`, or `skipped_empty`. |
| `idempotency_key` | `text` | No | Deterministic key built from user + digest type + period + channel. |
| `provider_message_id` | `text` | Yes | Resend, Pushover, or APNs message ID when sent. |
| `last_error_code` | `text` | Yes | Last sanitized failure code when status is `failed`. |
| `attempted_at` | `timestamptz` | Yes | Most recent attempt timestamp. |
| `retry_payload` | `jsonb` | Yes | Short-lived snapshot of the rendered email payload reused on mail retries without re-calling AI; cleared after 3 hours by retention cleanup. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Unique period constraint on `(`user_id`, `digest_type`, `period_start_date`, `period_end_date`, `channel`)`.

### `notification_preferences`

One user-scoped row stores independent daily/weekly email toggles, Pushover master and child toggles, date-only reminder time, encrypted Pushover user key, a masked key hint, verification timestamp, and sanitized connection state. The full user key is never exposed through application APIs.

| Column | Type | Null | Notes |
|---|---|---|---|
| `user_id` | `uuid` | No | Primary key and foreign key to `users.id`, with cascade delete. |
| `email_daily_enabled` | `boolean` | No | Defaults to `true`. |
| `email_weekly_enabled` | `boolean` | No | Defaults to `true`. |
| `pushover_enabled` | `boolean` | No | Defaults to `false`. |
| `pushover_task_reminders_enabled` | `boolean` | No | Defaults to `false`. |
| `pushover_daily_digest_enabled` | `boolean` | No | Defaults to `false`. |
| `pushover_weekly_digest_enabled` | `boolean` | No | Defaults to `false`. |
| `date_only_reminder_time` | `time` | No | Defaults to `08:00:00` in the user's persisted timezone. |
| `pushover_user_key_encrypted` | `text` | Yes | Fernet-encrypted provider user key; never returned by application APIs. |
| `pushover_user_key_hint` | `varchar(12)` | Yes | Masked display hint only. |
| `pushover_verified_at` | `timestamptz` | Yes | Most recent successful connection validation. |
| `pushover_connection_error_code` | `varchar(64)` | Yes | Sanitized latest connection failure code. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Row-level security uses the backend actor contract: `app.current_user_id` for user requests and `app.internal_job` for internal work.
- Hosted `anon` and `authenticated` roles have no privileges; `gust_app_runtime` receives only application read/write access.
- The full Pushover user key is encrypted at rest and never leaves the backend API.

### `ai_preferences`

One user-scoped row stores allowlisted AI and voice model selections per job (`dictation`, `extraction`, `categorization`, `email_summary`).

| Column | Type | Null | Notes |
|---|---|---|---|
| `user_id` | `uuid` | No | Primary key and foreign key to `users.id`, with cascade delete. |
| `selection` | `jsonb` | No | Validated provider/model key mapping per job. |
| `voice_settings` | `json` | Yes | `cloud_fallback`, `personalized_vocabulary`, and up to 40 `saved_terms`. Null means the defaults (both on, no saved words). Device engine choices are never stored here. |

Constraints and invariants:

- Row-level security uses `ai_preferences_actor_rls` scoped strictly to `app.current_user_id`.
- Hosted `anon` and `authenticated` roles have no privileges; `gust_app_runtime` receives application read/write access.

### `apple_installations`

One active iPhone APNs binding per user, storing the encrypted device token, signed APNs environment, and independent iOS alert preferences.

| Column | Type | Null | Notes |
|---|---|---|---|
| `user_id` | `uuid` | No | Primary key and foreign key to `users.id`, with cascade delete. |
| `token` | `text` | No | Fernet-encrypted APNs hex device token; never returned by application APIs. |
| `environment` | `varchar(12)` | No | `development` (APNs sandbox) or `production`. |
| `task_alerts` | `boolean` | No | Defaults to `false`. Enables per-task APNs reminders. |
| `daily_alerts` | `boolean` | No | Defaults to `false`. Enables daily APNs brief. |
| `weekly_alerts` | `boolean` | No | Defaults to `false`. Enables weekly APNs summary. |
| `show_task_title` | `boolean` | No | Defaults to `false`. When `false`, alerts carry only times and counts. When `true`, they include task titles, notes, checklist items, recurrence, and group names. |

Constraints and invariants:

- Row-level security uses `apple_installations_actor_rls` permitting `app.current_user_id` for user requests and `app.internal_job` for reminder/digest delivery and invalid-token revocation.
- Hosted `anon` and `authenticated` roles have no privileges; `gust_app_runtime` receives application read/write access.

### `mcp_access_tokens`

Per-user bearer tokens that let the user's own AI agent (for example Meta Muse) call the MCP endpoint at `/mcp` as that user. Created and revoked only from a signed-in browser session in Settings.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. Also the MCP `client_id` and the audit `token_id`. |
| `user_id` | `uuid` | No | Foreign key to `users.id`, cascade delete. The token acts only as this user. |
| `name` | `varchar(60)` | No | User label, for example `Muse`. Plain-text validated, not blank. |
| `token_prefix` | `varchar(16)` | No | Display only: `gust_mcp_` plus the first 4 secret characters. |
| `token_hash` | `varchar(64)` | No | Hex SHA-256 of the full token. Unique. The plaintext is never stored. |
| `access_level` | `varchar(16)` | No | `read` or `read_write` (check constraint). |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `expires_at` | `timestamptz` | No | Required: 30, 90 or 365 days after creation. |
| `last_used_at` | `timestamptz` | Yes | Updated at most once a minute per token. |
| `revoked_at` | `timestamptz` | Yes | Set on revoke, or for every token when the user turns agent access off. |

Constraints and invariants:

- Token format is `gust_mcp_` followed by 43 URL-safe characters (32 random bytes). The plaintext is returned once, in the create response with `Cache-Control: no-store`.
- At most 5 unrevoked, unexpired tokens per user (enforced in the service).
- A token is accepted only when it is unrevoked, unexpired, its user's email is still in `allowed_users`, and `users.mcp_enabled` is true. Every MCP request rechecks all four.
- Tokens are never deleted by the application; revocation is an update. User deletion cascades.
- Grants: `gust_app_runtime` has `SELECT, INSERT, UPDATE` only. Hosted `anon` and `authenticated` roles have no privileges.
- RLS: `mcp_access_tokens_actor_rls` (owner or internal job, all commands) plus `mcp_access_tokens_token_lookup` (`FOR SELECT` when `app.mcp_token_lookup = true`).

### `mcp_audit_events`

One row per MCP write tool call: what was changed, by which token, and the outcome. Holds IDs and sanitized codes only, never titles, descriptions or arguments.

| Column | Type | Null | Notes |
|---|---|---|---|
| `id` | `uuid` | No | Primary key. |
| `user_id` | `uuid` | No | Foreign key to `users.id`, cascade delete. |
| `token_id` | `uuid` | No | Foreign key to `mcp_access_tokens.id`, cascade delete. Must belong to `user_id`. |
| `tool_name` | `varchar(64)` | No | For example `create_task`. |
| `target_type` | `varchar(16)` | Yes | `task`, `subtask` or `group` (check constraint). |
| `target_id` | `uuid` | Yes | The affected row, when there is one. |
| `target_ids` | `json` | Yes | Batch creates only: JSON array of created task IDs. |
| `outcome` | `varchar(16)` | No | `ok`, `error` or `denied` (check constraint). |
| `error_code` | `varchar(64)` | Yes | Sanitized Gust error code, for example `read_only_token`. |
| `idempotency_key` | `varchar(64)` | Yes | Set only on successful creates that supplied one. |
| `created_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Partial unique index on `(token_id, idempotency_key)` where `idempotency_key is not null`. Create tools write their audit row in the same transaction as the create, so this index is what turns a retried call into a replay instead of a duplicate.
- Reads are not audited.
- Rows older than `MCP_AUDIT_RETENTION_DAYS` (default 90) are deleted in batches of 500 by the daily and weekly digest runs, under the internal-job actor.
- Grants: `gust_app_runtime` has `SELECT, INSERT, DELETE` only (delete for retention). Hosted `anon` and `authenticated` roles have no privileges.

### `rate_limit_counters`

Backend-owned shared counter table for fixed-window rate limiting and bounded abuse tracking.

| Column | Type | Null | Notes |
|---|---|---|---|
| `scope` | `text` | No | Logical action key, for example `capture_text:user` or `auth_entry:ip`. |
| `subject_key` | `text` | No | Sanitized subject identifier, typically a user UUID or client IP-derived key. |
| `window_start` | `timestamptz` | No | Inclusive fixed-window start timestamp in UTC. |
| `window_seconds` | `integer` | No | Window length in seconds. |
| `request_count` | `integer` | No | Current count in the active window. |
| `expires_at` | `timestamptz` | No | Cleanup cutoff after the window has safely elapsed. |
| `created_at` | `timestamptz` | No | Default `now()`. |
| `updated_at` | `timestamptz` | No | Default `now()`. |

Constraints and invariants:

- Primary key on `(`scope`, `subject_key`, `window_start`, `window_seconds`)`.
- This table is backend-owned operational state, not user-owned application data.
- Counters are updated atomically through upsert/increment logic.
- `scope` and `subject_key` are non-empty and bounded to 100 and 300 characters respectively.
- `request_count` cannot be negative.
- Fixed-window rows require `window_seconds > 0`; only `action_lock:*` sentinel rows may use `window_seconds = 0`.
- Expired rows may be deleted opportunistically without affecting active enforcement.
- Hosted `anon` and `authenticated` roles must not have table privileges on `public.rate_limit_counters`.
- The backend runtime role may hold only the read/write privileges needed for fixed-window enforcement.

### `alembic_version`

Alembic-owned operational metadata containing the single deployed application-schema revision.

Constraints and invariants:

- Exactly one revision row is present after migration bootstrap.
- Hosted `anon`, `authenticated`, and `service_role` roles have no table privileges.
- The backend runtime role has `SELECT` only and an RLS policy that exposes the revision row solely for the fail-closed startup compatibility check.
- Only the privileged migration role may insert, update, or delete revision metadata.
- The table is not part of the application API and contains no user-owned data.

## Cross-Table Rules

- `tasks.user_id`, `groups.user_id`, `subtasks.user_id`, `captures.user_id`, `reminders.user_id`, `digest_dispatches.user_id`, `notification_preferences.user_id`, `ai_preferences.user_id`, `apple_installations.user_id`, `mcp_access_tokens.user_id`, and `mcp_audit_events.user_id` must all match the owning `users.id`.
- `mcp_audit_events.token_id` must reference a token owned by the same user.
- `tasks.group_id` must reference a group owned by the same user.
- `subtasks.task_id` must reference a task owned by the same user.
- `reminders.task_id` must reference a task owned by the same user.
- `captures.id` may be referenced by tasks created from that capture for traceability and result summaries until retention cleanup removes the capture and nulls `tasks.capture_id`.
- `rate_limit_counters` is intentionally excluded from user-owned data rules and from end-user API exposure.
- `alembic_version` is operational migration metadata and is excluded from user-owned data rules and end-user API exposure.

## Indexing Guidance

The initial migration set should include indexes for:

- `groups (user_id, lower(name))` unique
- `groups (user_id, system_key)` unique where `system_key is not null`
- `tasks (user_id, status, group_id)`
- `tasks (user_id, needs_review)` for review filtering
- `tasks (user_id, due_date)`
- `tasks (series_id, status)` for recurrence checks
- `tasks (user_id, status, created_at desc, id desc)` partial on `deleted_at is null` for cursor pagination
- `tasks (user_id, status, completed_at desc, id desc)` partial on `deleted_at is null and completed_at is not null` for completed-task analytics ranges
- `subtasks (task_id)`
- `captures (user_id, created_at desc)`
- `captures (user_id, client_capture_id)` unique (`uq_captures_owner_client_id`) for idempotent iPhone capture replay
- `captures (expires_at)` for retention cleanup
- `reminders (status, scheduled_for)`
- `reminders (task_id)` unique
- `reminders (idempotency_key)` unique
- `reminders (claim_expires_at)` for reclaiming stuck claims
- `digest_dispatches (user_id, digest_type, period_start_date, period_end_date)` unique
- `digest_dispatches (idempotency_key)` unique
- `digest_dispatches (digest_type, period_start_date, period_end_date)`
- `extracted_tasks (user_id)` for user queries
- `extracted_tasks (capture_id)` for capture queries
- `extracted_tasks (user_id, status)` for pending task queries
- `mcp_access_tokens (token_hash)` unique, and `(user_id, created_at desc)`
- `mcp_audit_events (user_id, created_at desc)`, `(created_at)` for retention, `(token_id)`, and `(token_id, idempotency_key)` unique where `idempotency_key is not null`
- `rate_limit_counters (expires_at)` for bounded cleanup
- `rate_limit_counters (scope, subject_key, window_start, window_seconds)` primary key for atomic fixed-window enforcement

## Retention and Cleanup

- Capture rows are retained until `expires_at` (default 7 days). When `expires_at` passes, cleanup first nulls `transcript_text`, `transcript_edited_text`, and `source_text` without deleting captures that still have `pending` extracted tasks (preventing cascade loss of unapproved Review proposals). Resolved captures without a `client_capture_id` are hard-deleted after `expires_at`; resolved iPhone captures retain their minimal replay receipt until `expires_at + 30 days` before hard deletion.
- `digest_dispatches.retry_payload` snapshots are cleared by retention cleanup once `attempted_at` is older than 3 hours.
- Extracted task rows: **pending** tasks persist until user action (approve/discard); **approved/discarded** tasks are retained for 7 days and then cleaned up by the retention job.
- Reminder rows may be retained for legacy audit history.
- Digest dispatch rows are retained for idempotency and operational audit.
- Expired `rate_limit_counters` rows may be deleted in bounded cleanup passes.
- `mcp_audit_events` rows are deleted after `MCP_AUDIT_RETENTION_DAYS` (default 90) in bounded batches. `mcp_access_tokens` rows are kept, revoked or expired, as the record of what was granted.
- Task, subtask, group, and user retention policy is outside Phase 0 and should not conflict with reminder or capture cleanup.

## Deferred Decisions

The following are intentionally out of scope for the v1 schema contract:

- full-text search
- task-sharing or multi-user collaboration
- attachment storage
- recurring-series exception records
- provider payload archival
- minute-level delivery guarantees
