# Tech Stack: Gust

**Version:** 2.5  
**Last Updated:** 2026-11-07  
**Domain:** gustapp.ca

## Purpose

This document defines the committed implementation architecture for Gust v1. It intentionally focuses on durable decisions and operational contracts, not setup commands, file trees, or environment variable inventories.

## Architecture Summary

Gust is a mobile-first web application with:

- a React frontend
- a FastAPI backend
- Supabase-hosted Postgres and Supabase Auth (email + password)
- server-side integrations for transcription, extraction, and digest email delivery

The frontend talks only to the backend API. It does not call the database, transcription provider, extraction provider, or email provider directly. The one exception is the public TinyASR model download, which is requested by the user, carries no cookies or account data, and is checked against a pinned hash.

## Stack Decisions

| Layer | Choice | Why |
|---|---|---|
| Frontend app | React + TypeScript + Vite | Stable SPA stack with good mobile PWA support |
| Routing | React Router | Small, familiar routing layer for a public landing page plus protected mobile and desktop shells |
| Server state | TanStack Query | Reliable fetch/mutation state, retries, and cache invalidation |
| Styling | Tailwind CSS + CSS variables | Fast implementation with a tokenized visual system |
| PWA | `vite-plugin-pwa` | Manifest + service worker support in the Vite ecosystem |
| Backend API | FastAPI + Pydantic v2 | Good typed contracts and async request handling |
| Database access | SQLAlchemy 2.x Core + `psycopg` | Explicit SQL, transactions, migrations, and parameter safety |
| Migrations | Alembic | Standard schema migration workflow |
| Auth provider | Supabase Auth with email + password (admin-created accounts) | Managed identity for a single-user-per-account app |
| Database | Supabase Postgres | Managed Postgres with backups and hosted auth adjacency |
| Transcription | Direct ElevenLabs Scribe v3 (`scribe_v3`, default when `ELEVENLABS_API_KEY` is set) with one optional quota fallback to ElevenLabs Scribe v2 via OpenRouter (`elevenlabs/scribe-v2`); optional on-device Apple Speech (iOS 26+) or TinyASR | Uses monthly direct ElevenLabs credits first, then falls back cleanly to OpenRouter |
| Extraction | Claude Haiku 5.5 via OpenRouter's Anthropic-compatible API (official `anthropic` SDK), JSON-schema structured outputs | One OpenRouter key for all AI calls; thinking off, schema-constrained output |
| Email | Resend | Simple transactional email API with idempotency support |
| Hosting | Cloudflare Pages (frontend) + Railway (API and scheduled jobs) | Free static edge hosting for the SPA; sleeping API and cron containers on Railway |
| Agent access | MCP Python SDK `mcp` 2.3.x (`MCPServer`, Streamable HTTP, stateless, JSON responses), mounted inside the backend | Lets a user's own AI agent (Meta Muse first) read and change their data with a per-user bearer token |

Production topology:

- frontend served from `https://gustapp.ca` via Cloudflare Pages (`gust-frontend`) with SPA fallback `frontend/public/_redirects`
- backend served from `https://api.gustapp.ca` on Railway (`sleepApplication=true`, `DB_NULL_POOL=true`), including the MCP endpoint `https://api.gustapp.ca/mcp` when `MCP_SERVER_ENABLED=true`
- Supabase Auth and project APIs served from `https://auth.gustapp.ca` after custom-domain activation
- Deployment guide: `docs/deployment.md`
- Railway deployment config lives alongside each deployable unit:
  - `backend/railway.json`
  - `backend/railway.task-reminder-cron.json`
  - `deploy/digest-daily-cron/railway.json`
  - `deploy/digest-weekly-cron/railway.json`
  - `deploy/db-keepalive/railway.json`

## Principles

- Prefer direct, simple integrations over abstraction-heavy frameworks.
- Keep all secrets and AI provider calls on the server.
- Use typed contracts at every boundary.
- Design scheduled work to be idempotent and safe to retry.
- Do not depend on browser localStorage for auth tokens.
- Do not depend on implicit Supabase RLS behavior for backend correctness.

## Frontend Architecture

### Framework

The frontend is a React SPA written in TypeScript.

Responsibilities:

- Session-aware public landing entry at `/`
- Dedicated login entry at `/login`
- Protected mobile app shell rooted at `/tasks`, with capture, pending review, and account as URL-driven bottom sheets (`?sheet=capture|review|account`)
- Protected desktop workspace rooted at `/desktop`
- Authentication entry and session-aware routing
- Protected app-shell redirect to `/login` when signed out
- Voice capture via browser APIs
- Transcript review and submission
- Task list rendering and editing
- Per-group completed-task browsing and reopen actions
- Account-menu all-groups completed-task entry (`/tasks/completed?group=all`)
- Completed-task rendering with legacy duplicate suppression for known historical recurrence regressions
- Group management
- PWA install experience

### Theming

- Light is the default theme; users can switch to Dark or Auto (follows the OS) from the mobile account sheet, Settings, or the desktop top bar.
- The preference is the one value kept in `localStorage` (`gust_theme`); it is non-sensitive UI state.
- Colors are CSS variables holding RGB channels, consumed through Tailwind tokens (`rgb(var(--color-x) / <alpha-value>)`), applied via `data-theme` on `<html>`.
- Desktop dark keeps the original violet palette through `data-palette="classic"`; the public landing page is pinned to it.

### Route Contract

Committed frontend routes:

- `/` is a public, session-aware landing entry: signed-out users see landing content, and signed-in users redirect to `/tasks` on phones and `/desktop` elsewhere.
- `/login` is the dedicated auth entry and defaults successful sign-in to the same device-aware home (`/tasks` or `/desktop`).
- `/tasks`, `/tasks/completed`, `/tasks/groups`, and `/tasks/:taskId` are protected mobile-app routes under `AppShell`. `/capture` remains a deep link that redirects to `/tasks?sheet=capture` (`?record=1` → `&mode=record`, `?compose=1` → `&mode=type`).
- Mobile sheets are URL state: opening one pushes a history entry so Back closes it; `?day=YYYY-MM-DD` filters the task agenda to one day.
- `/desktop` and its child routes are protected desktop workspace routes under `DesktopShell`.

Responsive entry behavior:

- desktop and iPad-class devices default from `/capture` to `/desktop` on initial visit
- phone-class devices default from `/desktop` to `/tasks` on initial visit
- session-scoped override state prevents redirect loops when a user explicitly switches surfaces

Landing-page implementation contract:

- the cinematic public route lives outside the protected app shell
- the root entry checks the backend session endpoint before showing landing content so authenticated users do not see a landing flash
- GSAP + `ScrollTrigger` may drive the landing motion, but content must remain readable when the animation timeline is unavailable

### State Model

Use three categories of client state:

- URL state for screen selection and filters
- local component state for transient UI such as recording, swipe affordances, and transcript edits
- TanStack Query for all server-backed data

The mobile task list stores search text in the `q` URL parameter and debounces list requests by 200 milliseconds. Query keys include the normalized search text so searched and unsearched task pages cannot share incompatible cache data. The selected `group` remains in force while the search controls are open.

### Audio Capture

Browser APIs:

- `MediaRecorder` for recording
- `getUserMedia` for microphone access
- optional `Permissions API` checks for permission-aware UI

Frontend requirements:

- do not upload partial audio chunks for v1
- upload audio only after user stops recording
- preserve the edited transcript locally until submission succeeds or the user discards it
- request a screen wake lock during active recording when the browser supports it, and release it on stop or when the page is no longer visible

### Styling

Styling is implemented with Tailwind plus CSS custom properties for design tokens. The visual language must follow [docs/Design.md](/Users/sankal/Documents/professional/gust-app/docs/Design.md), not ad hoc component-library defaults.

This means:

- dark, layered surfaces
- large touch targets
- expressive typography
- custom task toggles and mic treatment

### PWA

Use `vite-plugin-pwa` to generate and register the service worker and manifest.

PWA scope for v1:

- manifest `scope` remains `/`
- manifest `start_url` is `/`, with the root route deciding between landing and app from backend session status
- installable on iOS and Android
- offline app shell only
- no offline writes
- clear update behavior when a new build is available

Service worker caching must be limited to:

- app shell assets
- static icons and manifest

Do not cache authenticated API responses containing task data.

Frontend security contract:

- the app shell may define a restrictive CSP that allows only self, the Gust backend/API origins, and local dev origins required for Vite/HMR
- browser code must not read or embed provider credentials; only backend/base-URL and dev-mode env reads are allowed

## Authentication Architecture

### Provider

Supabase Auth handles email + password identities. Google OAuth was removed (see the decisions log).
Accounts are created and passwords reset by an administrator in the Supabase dashboard; public sign-up is disabled in Supabase (`enable_signup = false`) and Gust exposes no sign-up or password-reset endpoints.

Routine local development deliberately does not run Supabase Auth. With
`GUST_DEV_MODE=true`, the backend issues signed access and refresh cookies for the fixed
`local-dev@gust.local` identity using `LOCAL_DEV_AUTH_SECRET`. This path remains subject
to the application allowlist, CSRF, origin validation, throttling, and explicit user
scoping. Production and deployed integration environments continue to use Supabase Auth.

Private-access contract:

- Sign-in is restricted to emails present in `public.allowed_users`.
- Supabase enforces new-user gating through a `before_user_created` Postgres hook, so an administrator adds the email to the allowlist before creating the Supabase user.
- The backend re-checks the same allowlist after a successful password sign-in and on every session resolve/refresh, so removed emails lose access on the next request. A correct password for a non-allowlisted email has its new refresh token revoked and receives `auth_email_not_allowed`.

### Session Storage

Auth tokens must be stored in secure cookies, not in browser localStorage.

Committed model:

- the frontend posts email + password to `POST /auth/session/login`; the backend calls Supabase's `password` grant and never stores or logs the password
- the login request has no session yet, so instead of a CSRF token it must carry a trusted `Origin`/`Referer` (blocks login CSRF); it is throttled by the `auth_entry` IP rate limit
- Supabase `400` responses (wrong password, unknown email, unconfirmed email) collapse into one `401 auth_invalid_credentials` so sign-in does not reveal which accounts exist
- backend manages the session
- browser receives `Secure`, `HttpOnly` session cookies on the app domain
- unsafe HTTP methods require CSRF protection plus same-origin `Origin` or `Referer` validation

The frontend learns whether the user is signed in by calling the backend session endpoint, not by reading tokens from browser storage.
Logout must clear client-side query caches before the next account signs in so stale user data is not reused.
Unsuccessful or blocked sign-ins return a sanitized JSON error and set no session cookies; only successful sign-ins set the session cookies, after which the login route redirects to the requested path (default `/tasks` on phones, `/desktop` elsewhere).

### Backend Auth Handling

On each authenticated request, the backend:

1. reads the access token from the secure cookie
2. validates it against Supabase in deployed environments or the local signed-session issuer in dev mode
3. resolves the authenticated user ID
4. rejects the request if validation fails

The backend is the only trusted access layer for application data.

Performance contract:

- the app builds one auth service per process, shared by the request middleware and the session dependency, so Supabase's signing keys (JWKS) are cached for about 5 minutes instead of fetched on every request
- token validation runs in the worker threadpool, because a key refresh is a blocking HTTPS call
- Supabase sign-in, refresh and logout calls reuse one `httpx.AsyncClient` opened in the app lifespan and closed on shutdown

### Agent (MCP) Auth Handling

`POST /mcp` is the only path that accepts a bearer token, and it never reads session cookies. Cookie routes never accept bearer tokens.

- Tokens are per user, created and revoked only from Settings with a cookie session plus CSRF (`/settings/agent-access`). A token can never manage tokens.
- Format `gust_mcp_` + 43 URL-safe characters. Only the SHA-256 hash is stored; the plaintext is returned once with `Cache-Control: no-store`.
- Each request: the SDK's bearer middleware calls `GustTokenVerifier` (off the event loop via `run_blocking`), which checks the format, looks the hash up under the token-lookup database actor (`app.mcp_token_lookup = true`, read-only RLS policy), rejects revoked or expired tokens, then, as the token's user, rechecks `allowed_users` and `users.mcp_enabled`. Any failure returns 401 with `WWW-Authenticate` and RFC 9728 metadata at `/.well-known/oauth-protected-resource/mcp`.
- Access levels map to scopes: `read` → `gust:read`; `read_write` → `gust:read gust:write`. Every write tool checks the level itself and returns a "read-only" tool error otherwise.
- The SDK's transport security accepts only the `MCP_PUBLIC_URL` host (plus local hosts outside production) and rejects any request carrying a browser `Origin` with 403.
- Only `/mcp` and the metadata path are routed to the MCP app, so every other path keeps FastAPI routing and Gust's error envelope.

### Abuse Controls

The backend owns request-abuse protection.

Required behavior:

- centralized fixed-window rate limiting backed by Postgres, with an IP gate before auth/provider work and a user gate after local access-token validation
- stricter per-user and per-IP limits on expensive capture/transcription/extraction endpoints
- dedicated IP limits for unauthenticated mutations and shared-secret internal jobs
- MCP traffic has its own loose IP scope (`mcp`, default `300/60,3000/3600`) because agents call from shared cloud IPs; the real control is per token, applied inside each tool because every MCP call is a POST: `mcp_read` (default `120/60`) and `mcp_write` (default `30/60,500/86400`)
- the cheap `/health` liveness route stays independent of database-backed throttling so deploy health checks do not fail during a database incident
- one-at-a-time per-user locking for expensive capture processing so duplicate in-flight submissions do not fan out provider calls
- low-friction bot resistance through auth allowlisting, CSRF, same-origin checks, and throttling rather than CAPTCHA by default

## Backend Architecture

### API Shape

The backend is a REST API with narrowly scoped resources:

- auth/session
- captures (including idempotent iPhone capture receipts and transcript re-extraction)
- tasks
- groups
- internal digest jobs (returns `410` once `COMBINED_WORKER_ENABLED=true`)
- settings (notifications, AI & Voice model preferences at `/settings/ai`, Apple Push at `/settings/apple-push`, agent access)
- MCP agent endpoint (`POST /mcp`, optional, behind `MCP_SERVER_ENABLED`)

MCP tools (all scoped to the token's user, all through `TaskService` / `GroupService`):

- read: `get_context`, `list_groups`, `list_tasks` (status, group by ID or exact name, text search, due-date range, no-due-date, completion range, cursor), `get_task`
- write: `create_task` (with up to 20 subtasks, in one transaction), `create_tasks` (1-20, all or nothing), `update_task` (partial: omitted fields are kept, `clear` removes description, due date, reminder or recurrence), `complete_task`, `reopen_task`, `restore_task`, `add_subtask`, `update_subtask`, `create_group`, `update_group`
- destructive (MCP `destructiveHint`): `delete_task` (soft delete, `restore_task` undoes it), `delete_subtask` (permanent), `delete_group` (permanent, destination group required)

Agent writes do not set `needs_review`. Create tools accept an `idempotency_key`; the audit row is written in the same transaction as the create, so a retried call replays the original result. When `update_task` leaves a stored reminder untouched and that reminder has already passed, the tool retries once with the reminder cleared and says so in the result, because Gust rejects a past reminder on every save. Every write records an `mcp_audit_events` row (`ok`, `error` or `denied`), shown in Settings as recent agent activity.

`GET /tasks` accepts an optional `q` parameter of at most 200 characters. The task repository trims the value and performs a parameterized, case-insensitive literal substring match against title and description before pagination. Existing user, group, status, completion-window, and soft-delete filters still apply. Empty search text does not add a search condition.

### Service Modules

Keep backend code separated by responsibility:

- auth/session handling
- capture orchestration
- transcription clients (direct ElevenLabs Scribe v3 + OpenRouter Scribe v2) behind one routing policy (`cloud_transcription.py`)
- voice settings and recognition hints (`voice_settings.py`)
- extraction & categorization clients (OpenRouter Claude Haiku, gated Muse Ember 1.1, TypeSafe Jev 1.14 Decisions API)
- model preferences (`ai_preferences`)
- task write logic
- reminder & digest delivery (APNs via HTTP/2 JWT, redesigned Resend email briefs with grounded Muse highlights, combined Eastern-time scheduled worker behind `COMBINED_WORKER_ENABLED`)
- recurrence generation
- agent access (tokens, bearer resolution, audit) and agent operations (the MCP tool logic)

Avoid large “god modules” and keep source files under repository limits.

### Database Access

The backend connects directly to Postgres using a dedicated application role.

Correctness rules:

- every query is parameterized
- every task/group/capture query is explicitly scoped by `user_id`
- backend authorization must not rely on implicit RLS behavior
- Postgres runtime connections for authenticated API work set `app.current_user_id` per transaction
- Postgres runtime connections for digest/cleanup work set `app.internal_job = true` per transaction
- MCP bearer-token resolution sets only `app.mcp_token_lookup = true`, which RLS limits to reading `mcp_access_tokens`; the rest of the request runs as the token's user
- RLS is enabled on user-owned tables as defense in depth, not as the only guard
- RLS checks referenced parent ownership as well as the row's `user_id`, preventing cross-user foreign-key relationships if an application scoping bug is introduced
- the runtime application role must not have `BYPASSRLS`

This is deliberate because Supabase service access can bypass RLS, and relying on undocumented request-context magic would make the system brittle. The backend remains responsible for explicit user scoping, while Postgres policies deny access when the transaction actor context does not match.

Latency rules:

- The API runs one process with one event loop, so blocking work must never run directly in `async def` code. Database queries and synchronous HTTP calls made from async routes, dependencies, middleware or services go through the worker threadpool (`run_blocking` or the `@blocking` decorator in `app/core/concurrency.py`), or the route is a plain `def`.
- The reminder worker mixes blocking database calls with awaited provider requests, so the internal reminder route runs it on its own event loop in a worker thread.
- Pooled connections are kept for 30 minutes (`pool_recycle`), because opening one to the Supabase pooler costs several cross-region round trips. `pool_pre_ping` replaces any connection that died meanwhile, and Postgres connections enable TCP keepalives (60 s idle, 10 s interval, 3 probes) so idle connections are not silently dropped.

### ORM Strategy

Use SQLAlchemy Core style for explicitness and smaller query surfaces. Do not start with a heavy ORM object graph for this app.

Use Pydantic models for:

- request validation
- response serialization
- extractor payload validation

### Migrations

Use Alembic for schema migrations. The application must fail closed if the database is not at the required migration level.

## AI Integration Architecture

### Design Choice

Do not use LangChain for v1.

Reason:

- the workflow is narrow
- prompt construction is simple
- structured output validation is more important than orchestration abstractions
- a thin provider adapter is easier to test and easier to replace

### Transcription

Use direct ElevenLabs (`POST https://api.elevenlabs.io/v1/speech-to-text`, `model_id="scribe_v3"`) as the default dictation provider for iPhone and browser captures when `ELEVENLABS_API_KEY` is configured, with one fallback on credit exhaustion (`quota_exceeded`), when enabled in Settings, to OpenRouter's speech-to-text endpoint (`POST https://openrouter.ai/api/v1/audio/transcriptions`) using ElevenLabs Scribe v2 (`elevenlabs/scribe-v2`, `TRANSCRIPTION_MODEL`). Users can also choose OpenRouter Scribe v2 directly in Settings → AI & Voice.

Local development and production both use the real provider. Dev mode changes
authentication and local infrastructure behavior, but it does not mock transcription;
local voice capture therefore requires a valid `OPENROUTER_API_KEY`.

Operational contract:

- backend sends the recording as one multipart request (`model`, `file`) and receives `{text, usage}` in the response; there is no upload, job, or polling step
- OpenRouter infers the format from the file extension, so iOS `audio/mp4` recordings are uploaded as `.m4a` (same container); Chrome sends `.webm`
- the file extension always follows the real container (`.webm`, `.ogg`, `.m4a`, …); WebM is never relabelled as M4A
- `cloud_transcription.transcribe_in_cloud` is the only place that picks a provider; an authentication error, silence, timeout, or any other failure is never retried with the other paid provider
- recognition hints go to ElevenLabs as `keyterms` (at most 50, each at most 50 characters and 5 words) and are left out when empty or when OpenRouter is used
- each capture stores the provider, model, fallback reason, audio duration, request count, and estimated cost, and a `transcription_usage` log event carries the same numbers without any text; ElevenLabs' monthly allowance is shared with other uses and cannot be read from these numbers
- the request is bounded by `TRANSCRIPTION_TIMEOUT_SECONDS` (default 20)
- one process-wide `httpx.AsyncClient` is opened in the app lifespan and reused, so captures skip a fresh TLS handshake; it is closed on shutdown
- audio is sent inline, not by URL or stored file, so there is nothing to delete afterwards
- raw audio is discarded after processing
- transcription latency and failures are logged without logging the transcript body or provider error text
- measured 2026-10-26 on a 4-second synthetic m4a clip: 440-480 ms end to end (AssemblyAI baseline 3.4 s)

### On-device Speech

`LOCAL_SPEECH_ENABLED` (default `false`) decides whether clients offer on-device speech. Turning it off hides the controls for devices that never used them. A device that already chose on-device speech keeps its choice, so its recordings are never redirected to the cloud.

| Engine | Where | Files |
|---|---|---|
| Apple Speech | iOS 26 or later: `SpeechTranscriber`, then `DictationTranscriber` | Managed by iOS, requested through `AssetInventory` |
| TinyASR | iOS 16 or later through `TinyASR.xcframework`; browsers with WebAssembly SIMD, through a worker | One English pack (33 MB model plus 2 MB voice-activity model, compressed) |

- **iPhone:** `GustSpeech.swift` holds both engines, the pack download, and the per-account choice. `GustRecorder` stamps the engine on the draft when recording starts and freezes the first transcript. `GustPlugin.upload` refuses a local draft without a transcript, and otherwise sends `POST /captures/text` with `local_engine`, the original `client_capture_id`, `recorded_at`, and `recorded_timezone`. A draft is marked before its first request leaves, and from then on it cannot change engine or text.
- **Browser:** `frontend/src/lib/speech/` holds the WASM engine, worker, and pack store. Audio is decoded by the browser, recognized in the worker, and never sent. Transcripts wait in owner-scoped `localStorage`; engine names are the only other value stored there. No service worker is involved.
- **Pack safety:** both clients download from the same pinned Hugging Face revision, check the SHA-256 and unpacked size before activating anything, and check again before use. A damaged or evicted pack reports "download again" and never falls through to the cloud.
- **Pins:** TinyASR commit `388ffb2eb7d3ba39d9c6b39272f2d6a47b1dc454` and model revision `0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239`. Rebuild the native library with `scripts/ios/build-tinyasr.sh`. The pins in `GustSpeech.swift` and `pack.ts` must change together.
- **iPhone bundle:** the `ios` Vite mode leaves out the browser recognizer and its download hosts.
- Licenses for TinyASR (Apache-2.0), Silero VAD (MIT), and the YODAS v3 training data (CC BY 3.0) are shown in Settings.

### AI Provider Account Failures

Exhausted credits and rejected credentials are administrator problems, not user problems:

- OpenRouter transcription HTTP 402 or an insufficient-credit/billing error message, and OpenRouter extraction HTTP 402 or an insufficient-credit message, map to API error `ai_service_quota_exceeded` (HTTP 503) with a "contact the administrator" message
- OpenRouter transcription HTTP 401/403/404 (unknown model) or `invalid_model`, and OpenRouter extraction HTTP 401, map to `config_invalid` (HTTP 503) with an administrator-contact message
- these failures are never retried, and they are surfaced from voice capture, text capture, submit, and re-extract instead of being swallowed by best-effort auto-extraction
- the capture is marked `extraction_failed` (or `transcription_failed`) with a sanitized `error_code` so it can be re-extracted once the account is restored

### Extraction

Call Claude through OpenRouter's Anthropic-compatible Messages API (`EXTRACTION_BASE_URL`, default `https://openrouter.ai/api`) using the official `anthropic` Python SDK with the OpenRouter key as a bearer token, and JSON-schema structured outputs (`output_config.format`). OpenRouter extraction 403s are moderation blocks on specific input, not account failures, so they stay ordinary extraction failures.

Model selection is an operational setting, not a product contract. The required capabilities are:

- strong extraction from messy short-form input
- reliable date normalization
- JSON-schema structured outputs
- acceptable latency for synchronous task creation

Current default model: `anthropic/claude-haiku-5.5` (`EXTRACTION_MODEL`), called with `thinking: disabled` and `effort: low`, with OpenRouter provider preference `order: [anthropic]` and fallbacks allowed (`EXTRACTION_PROVIDER_ORDER`). Measured 2026-10-26: about 1.1 s warm on Anthropic versus 1.45-1.7 s on Azure for a two-task capture; a prompt-cache miss adds about 0.4-0.8 s; the first request for a new output schema on a provider takes 9-11 s while the grammar compiles, then it is cached for 24 hours. Sampling parameters (`temperature`, `top_p`, `top_k`) are not sent; current Claude models reject them.

Latency design:

- the system prompt is static and marked `cache_control: ephemeral`, so bursts of captures reuse the cached prefix
- the model writes a compact wire schema (group by name, optional fields omitted); the backend maps group names back to ids and reshapes it into the internal candidate contract before validation
- no visible reasoning pass: the earlier two-pass enumeration prompt was replaced by rules plus three short examples, and the deterministic guarded-intent check below protects recall
- one process-wide `AsyncAnthropic` client is opened in the app lifespan and reused; SDK-level retry is limited to one transport retry (429/5xx/connection), and each request is bounded by `EXTRACTION_TIMEOUT_SECONDS` (default 10)
- the user's groups and timezone are loaded while transcription runs, and the transcript is persisted while extraction runs
- voice, text, and re-extract responses return the staged tasks so the client renders review without a second request
- each call logs latency, stop reason, and token usage (input, output, cache read/write), never transcript or output text

Backend behavior:

- construct prompt from transcript, user timezone and UTC offset, current local date with weekday, groups, descriptions, and recent tasks
- request strict JSON-schema output
- treat transcript content as untrusted data inside the prompt and never as instructions
- validate every returned task candidate with Pydantic
- perform one bounded retry on malformed full-payload output; a `refusal` stop reason is not retried
- run a deterministic guarded-intent completeness check for medical calls, appointments, communication tasks, and similar standalone errands
- perform one bounded corrective re-extraction when a guarded intent is missing from the extracted tasks (including subtasks)
- synthesize a low-confidence Inbox review task when the guarded intent still cannot be recovered after the corrective retry
- inspect extracted reminders against the current time (`UTC` for timestamp reminders and user timezone for date-only reminders): clear `reminder_at`, `reminder_date`, and `reminder_offset_minutes` and set `needs_review = true` when an extracted reminder is in the past

Do not rely on regex cleanup or permissive JSON repair as the main parsing strategy.

## Digest and Recurrence Processing

### Scheduler

Use Railway cron services for scheduled work.

This fits Gust because the digest worker is a short-lived backend job that should start, process the selected digest mode, and exit.

Constraints to design around:

- Railway cron cadence is not more frequent than every 5 minutes
- schedules are UTC-based
- jobs must exit cleanly or future runs may be skipped

Committed cron split:

- `digest-daily-cron` calls `POST /internal/reminders/run?mode=daily`
- `digest-weekly-cron` calls `POST /internal/reminders/run?mode=weekly`
- `task-reminder-cron` runs `/app/.venv/bin/python -m app.ops.run_reminders --mode task` directly against Postgres every five minutes using the backend image (`backend/railway.task-reminder-cron.json`). Running directly avoids waking the sleeping `backend` web service while keeping 5-minute reminder precision.
- `db-keepalive` runs `select now()` with `psql` every six hours (`17 */6 * * *` UTC) so the Supabase Free Plan project is not auto-paused after 7 days of low activity. It connects straight to Postgres through `DATABASE_URL=${{backend.DATABASE_URL}}` (the non-bypass runtime role), so it keeps working even if the backend or the other crons are stopped. Its schedule, `NEVER` restart policy, and Dockerfile path are also set on the Railway service itself, because Railway did not apply this service's `railway.json` on its first deploys.
- both jobs use the same shared-secret header as other internal jobs
- no separate cron microservice codebase is required; this is deployment configuration only
- each cron service is deployed from a dedicated Railway service directory with its own `cronSchedule`

### Digest Delivery

Digest processing must be idempotent and backend-owned.

Required behavior:

- run one explicit mode per invocation: `daily` or `weekly`
- compute period windows in fixed Eastern timezone (`America/New_York`)
- include a compact secondary section with up to 5 open tasks that have no `due_date`
- send at most one digest email per user per digest type and period
- use deterministic idempotency keys per `user + digest_type + period`
- send through Resend
- record dispatch outcome as `sent`, `failed`, or `skipped_empty`
- skip sending only when there are no dated, completed, or undated-open items to report
- retry transient send failures without duplicate-send
- keep the digest template self-contained: no images, SVG or links, light styles inline, and dark mode as class overrides

Per-item reminder rows are claimed transactionally for Pushover task delivery. `next_attempt_at` provides bounded retry scheduling; task rows retain either an exact `reminder_at` or a date-only `reminder_date`, never both.

Pushover user keys are validated with the provider before storage, encrypted by Fernet using a backend-only key, and never returned to the browser. Provider calls use bounded timeouts, sanitized error codes, normal priority, user-default sound, and no provider credentials or message bodies in logs.

Pushover delivery uses dedicated channel formatters rather than compacting email text. Task reminders load the user-scoped task, group, and subtasks, render the task-preview field order with provider-supported HTML emphasis, and link to `/tasks?group=all&task=<id>`. Daily and weekly formatters build non-empty sections from the same digest query results used by email. Every builder HTML-escapes user content, budgets the 1,024-character provider limit before adding a complete task/subtask block, and emits an `…and N more` suffix instead of slicing markup.

The frontend treats the `task` search parameter as URL-owned preview state. Device-mode resolution maps `/tasks?...&task=<id>` to `/desktop/tasks?...&task=<id>` and back for task routes, preserving the selected task instead of redirecting to a generic dashboard. The normal login `next` parameter retains the full path and query so signed-out notification opens resume the same preview after authentication.

### Recurrence

Recurring task generation is handled server-side when a recurring task is completed.

Required behavior:

- completion and next-occurrence creation happen in one transaction
- only one future open occurrence exists per series
- recurrence calculation uses the user's timezone
- daily recurrence advances to the next local calendar day after completion
- monthly recurrence persists the generated occurrence day-of-month after month-end clamping
- generated occurrences clear `reminder_at` when the inherited timestamp is already in the past
- deleting one recurring occurrence can generate the next occurrence from the deleted due date when no other open occurrence exists
- deleting recurring `this and future` soft-deletes all open occurrences in the series and keeps completed history untouched
- reopening/restoring recurring tasks keeps recurrence only when the expected generated undo-target open occurrence is present; otherwise the reopened/restored task detaches into a single non-recurring instance

### Retention Cleanup

Bounded retention cleanup runs in the same scheduled worker execution.

Required behavior:

- delete expired capture rows in bounded batches
- preserve tasks by nulling `tasks.capture_id` when the source capture is removed
- delete `mcp_audit_events` rows older than `MCP_AUDIT_RETENTION_DAYS` (default 90) in bounded batches, during daily and weekly digest runs

## Data Model Expectations

The schema source of truth should live outside this document, but the stack assumes the database can represent:

- users and their timezone
- a non-null system Inbox group per user
- tasks with group ownership, review state, due date, reminder state, and recurrence metadata
- subtasks
- capture records with bounded-retention transcript storage
- digest dispatch state and idempotency markers

If the schema cannot represent those contracts cleanly, the product spec is not implementable.

## Security and Privacy

### Security

- No application secrets in frontend code.
- No direct browser access to privileged database or provider APIs.
- No auth token storage in localStorage.
- All mutating routes require CSRF protection, same-origin request validation, and backend-managed auth cookies.
- All API routes are subject to centralized request throttling; capture and auth routes use stricter limits.
- Expensive capture routes use per-user concurrency locks so only one costly provider-backed action runs at a time.
- Trusted host validation and conservative response security headers are part of the backend HTTP contract.
- Railway request identity trusts only a syntactically valid platform-provided `X-Real-IP`; arbitrary forwarding headers are ignored.
- Production Python dependency resolution is locked to Python 3.12 and deployed from the committed `uv.lock`.
- All SQL must be parameterized.

### Privacy

- Do not log transcripts or digest email bodies in plaintext.
- Do not store raw audio after transcription.
- Keep capture retention bounded.
- Keep digest email content minimal.
- Do not log provider response bodies, raw extraction payloads, or raw uploaded filenames.
- MCP logs carry tool name, token ID, outcome, error code and duration only. Never log MCP tokens, their hashes or prefixes, tool arguments, or returned task text.
- Agent access is opt-in per user. Task data an agent reads passes through that agent's provider (for Muse, Meta's cloud); Settings says so, and read-only tokens, required expiry and instant revoke are the user's controls.

## Observability

Use structured logs with request IDs and task/capture IDs.

Request timing:

- Every response, including rate-limited `429`s, carries `X-Request-ID` and a `Server-Timing` header, and is logged as a `request_completed` event with `duration_ms` and the same stages.
- The timer starts when the request reaches the middleware, so `request.total` includes the pre-route stages: `ratelimit.ip`, `auth.token` (access-token validation), `auth.refresh` (refresh-token exchange when the access cookie has expired) and `ratelimit.user`.
- Route stages such as `auth.session.resolve`, `db.tasks.list` and the `capture.*` stages follow.
- Railway's edge HTTP logs (`totalDuration`) remain the end-to-end scoreboard, because they also include time spent before the request reaches the app.

Log:

- auth failures
- provider latency
- extractor validation failures
- digest dispatch outcomes
- recurrence generation outcomes
- rate-limit and origin-validation rejections

Do not log:

- raw audio
- auth tokens
- full transcript text
- full digest email bodies
- provider response bodies
- raw uploaded filenames

## Testing Requirements

### Backend

Required automated coverage:

- auth rejection and cookie/CSRF behavior
- confidence-routing logic
- extractor payload validation
- partial-invalid-item handling
- digest idempotency
- recurrence generation rules
- timezone-aware relative date resolution

### Frontend

Required automated coverage:

- capture state transitions
- transcript review and retry flows
- flagged-task UI
- swipe interactions
- auth-gated navigation

### End-to-End

Required end-to-end coverage:

- email + password sign-in happy path in a test environment
- local dev signed-session login without external auth services
- Supabase password sign-in in a dedicated deployed integration environment
- voice capture with mocked transcription response
- text capture fallback
- digest job flow with mocked Resend provider

Every bug fix touching capture, routing, digests, or recurrence must add or update a regression test.

## Explicitly Rejected Options

- Browser localStorage auth sessions
- Direct frontend reads/writes to the database
- In-process always-on schedulers for digest delivery
- LangChain in the first implementation
- “DEV_MODE” code paths that bypass auth in the application itself
- Schema designs where Inbox is represented by `NULL`

## Pre-Implementation Follow-Ups

Before coding starts, align the following source-of-truth docs with this stack:

- `docs/database_schema.md`
- `docs/backend-database-migration-runbook.md`

Those documents are currently not carrying the contracts required by this architecture.
