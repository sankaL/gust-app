# Decisions Made

## 2026-12-31 18:50 EST

- **One cloud speech policy for every client:** `cloud_transcription.py` is the only code that picks a provider. The browser used to go straight to OpenRouter whatever Settings showed. It now honors the same saved choice as the iPhone. Only a confirmed ElevenLabs quota error may use OpenRouter Scribe v2, once, and the owner can switch that off. Authentication errors, silence, and timeouts never reach a second paid provider.
- **On-device speech is decided at the draft, and the draft is frozen before the first request:** The engine is stamped when recording starts, the first transcript is final, and a mark is saved before any request leaves. After that mark neither engine nor text can change, because the server ties one payload to one capture ID. The mark is undone only for errors that prove no connection was made. Local audio reaches the cloud only through an explicit "Use cloud instead" confirmation.
- **On-device text reuses `/captures/text`:** A `local_engine` field records where the text came from, so these captures stay voice captures in review and reporting, with no provider cost.
- **Model files come from a pinned public address, not from Gust:** The plan asked for self-hosted files. The production web host was retired on 2026-12-18, and the marketing site has a 25 MB file limit, so both clients download from one pinned Hugging Face revision and refuse anything whose SHA-256 differs. The engine code itself ships with each client. Moving to Gust storage later means changing one URL in two files.
- **Apple Speech only on iOS 26 or later:** Older iPhones mark it unavailable and can use TinyASR, instead of adding a second, older Apple API with weaker on-device guarantees.
- **English only for now:** The pinned pack covers English, Russian, and Ukrainian, and Gust asks for English.
- **Vocabulary is on by default (confirmed by the owner):** Group names and saved words fixed "Kalo" and "Parley" without inserting them into unrelated sentences. The cost is about $0.05 per audio hour on top of $0.20, and group names are shared with ElevenLabs. Apple's recognizers accepted the list but ignored it in tests, and Settings says so.
- **On-device speech ships off:** `LOCAL_SPEECH_ENABLED` defaults to false. Turning it off later hides the choice but never redirects a device that already uses it.

## 2026-12-27 13:31 EST

- **iPhone alerts carry a short and a long version in one standard alert:** The title, subtitle, and first body lines are the short version, and iOS shows the full body when the alert is held. This was chosen over a Notification Content Extension, which would add a second signed target to maintain and only work after an app update. All wording lives in `push_messages.py`, including the on-device "ready to review" alert, whose text the server returns in the iPhone capture response as `alert`. Bodies are cut at whole lines to stay inside Apple's 4,096-byte payload limit.
- **`show_task_title` now covers all task details:** The switch is relabelled "Show task details in notifications" and its column name is unchanged, so no migration is needed. On, it sends notes, checklist items, recurrence, and group names through Apple as well as titles. Off (still the default), alerts improve only by adding times and counts.

## 2026-12-20 13:03 EST

- **Single-shot startup bootstrap & sleep-safe DB pooling (`GET /auth/session/bootstrap`):** Replaced the 4-request, 2-wave cold-start waterfall (`GET /auth/session` → `GET /groups`, `GET /tasks`, `GET /captures/pending-tasks`, totaling ~15 fresh Postgres connections under Railway's `DB_NULL_POOL=true`) with one gzipped `GET /auth/session/bootstrap` endpoint using 2 DB checkouts total (1 combined IP+user rate-limit checkout when the JWT signing key is cached locally + 1 single transaction for allowlist/session lookup, groups, open tasks, and pending captures). Added a sleep-safe short-TTL connection pool (`keepalives=0`, `pool_size=3`, automatic `engine.dispose()` after 45s of inactivity) when `DB_NULL_POOL=true` so active bursts reuse warm TCP+TLS Postgres connections (~170ms saved per checkout) while idle sockets still close completely so Railway sleeps cleanly after 10 minutes. Also batched Postgres `set_config` calls into a single SQL round trip, throttled expired rate-limit counter deletion to once per 60 seconds per process, added `GZipMiddleware(minimum_size=500)`, and added bounded non-blocking Supabase JWKS pre-warming during FastAPI lifespan startup.
- **Native iOS T=0ms launch prefetch + owner-scoped file-protected zero-token snapshot cache:** Started Keychain preload, disk snapshot load, and (on device) parallel `GET /auth/session/bootstrap` (or `/health` wake-up when signed out) inside `AppDelegate.didFinishLaunchingWithOptions` so network/TLS/Railway wake-up runs concurrently with `WKWebView` initialization. Cached workspace snapshots live under `Application Support/GustCache/<owner>/bootstrap.json` with `FileProtectionType.completeUntilFirstUserAuthentication`, `isExcludedFromBackup = true`, serialized disk I/O, and mandatory `csrf_token = null` stripping (zero cookies, auth tokens, or CSRF tokens ever persisted outside Keychain). Snapshots clear immediately on logout, `401`, `403`, `signed_in: false`, or owner change.
- **Zero-waterfall frontend hydration & flash-free native chrome:** Matched `LaunchScreen.storyboard`, `GustViewController` (`WKWebView`), and inline `<head>` styles to Gust's light (`#ecf1ed`) and dark (`#12172b`) surface colors with theme preference synced to `UserDefaults` (`gust_theme_native`). Hydrated `QueryClient` before first React mount in `main.tsx` from `gustNative.bootstrap()`, eagerly bundled `AppShell` and `TasksRoute` to remove lazy-route `<Suspense>` waterfalls while lazily deferring closed sheets/modals (`CaptureSheet`, `ReviewSheet`, `TaskPreviewModal`, `TaskDeleteDialog`, `OfflineCapture`, `ManageGroupsRoute`), fixed the 1-frame `TimezoneSyncGate` flash when device timezone matches session timezone, and added non-blocking `"Updating tasks…"` / `"Offline · Saved view"` UX banners when rendering from snapshot while live sync runs or fails offline.

## 2026-12-18 14:38 EST

- **Fixed iOS recording finalization bug (`GustRecorder.swift`):** `GustRecorder.start()` computed `activeFolder` via `URL.appendingPathComponent(_:)` *before* creating the directory on disk (`hasDirectoryPath == false`), whereas `stopForFinalization()` computed `folder` *after* the directory existed (`hasDirectoryPath == true`, trailing slash). In Swift `Foundation.URL`, those two URLs are not equal, so `guard folder == activeFolder` threw `signInRequired` before `interrupt()` could stop `AVAudioEngine`, leaving the mic running and hiding the active draft from `Saved recordings`. Fixed by passing `isDirectory: true` consistently in `directory(_:_:)`, checking explicit `activeOwner == owner` in `stopForFinalization()`, closing `AVAudioFile` explicitly on iOS 18+, and reconciling `recordingState()` on stop error in `useNativeRecorder.ts`.
- **Completed Railway combined-worker cutover and iOS-only retirement:** Set `COMBINED_WORKER_ENABLED=true` on Railway `task-reminder-cron` (now the default in `Settings`), deleted Railway `digest-daily-cron`, `digest-weekly-cron`, and `frontend` services along with Pushover and `INTERNAL_JOB_SHARED_SECRET` env vars, and removed Pushover backend/frontend code, `/internal/reminders`, legacy `deploy/*-cron/` wrappers, desktop routes/components/hooks, `LandingRoute`, `gsap`, `@dnd-kit/react`, and `vite-plugin-pwa`. Kept Alembic migration history (`0001..0021`) and `notification_preferences` Pushover DB columns intact for a safe rollback window, and preserved the local Docker dev stack (`Makefile`).

## 2026-12-18 09:30 EST

- Updated Settings → AI & Voice model lineup and defaults per owner request, removing the `ENABLE_MUSE_EXTRACTION` env gate so all OpenRouter models are selectable directly from the UI without extra feature flags.
- **Dictation:** Restricted choices to direct ElevenLabs Scribe v3 (`scribe_v3`, default when `ELEVENLABS_API_KEY` is set) and OpenRouter ElevenLabs Scribe v2 (`elevenlabs/scribe-v2`). When direct ElevenLabs hits `quota_exceeded` (monthly credits exhausted), iOS capture automatically falls back to OpenRouter Scribe v2; legacy stored `"voxtral"` selections normalize cleanly to `"openrouter_scribe"`.
- **Task extraction & Email summary:** Set `meta/muse-ember-1.1` as the default for both, alongside `anthropic/claude-haiku-5.5` and `~openai/gpt-terra-latest` (plus `formatted` no-AI option for email summaries).
- **Group assignment:** Set TypeSafe Jev (`~typesafe/jev-latest`) as the default Decisions API model, alongside `openai/gpt-6-luna-decisions`, `~google/gemini-decision-latest`, and `extractor` (reuse extraction model without a second call).

## 2026-12-17 23:48 EST

- Implemented the full pre-enrollment Gust iOS foundation while waiting for Apple Developer enrollment confirmation, keeping production untouched (`COMBINED_WORKER_ENABLED=false`, Pushover/web clients compatible, and no legacy service/code deletions yet).
- Kept iOS session tokens strictly out of WebView storage by routing all API requests through a Swift Keychain-backed transport (`GustTransport`) with fixed origin (`capacitor://localhost`), route/method allowlisting, no off-host redirects, and `URLSession` background uploads (`GustBackgroundUpload`) reconciled via `(user_id, client_capture_id)` + SHA-256 payload fingerprints.
- Separated capture transcript expiry (7 days) from pending Review proposal lifetime in `delete_expired_captures`, retaining minimal iPhone replay receipts for 30 days past expiry so delayed replays never duplicate tasks and unapproved proposals never cascade-delete.
- Made `disconnect_pushover` reconcile reminders through the same Apple-or-Pushover check as settings updates so disconnecting Pushover during cutover never cancels active Apple Push reminders.
- Named the new migration `0021_ios_capture_delivery` RLS policies `ai_preferences_actor_rls` and `apple_installations_actor_rls` and added them (plus `notification_preferences`) to `scripts/prod/check-postgres-rls.py` to keep production RLS verification uniform.

## 2026-12-17 23:12 EST

- The owner chose a private iPhone-only release using Parley’s approach. The existing backend and Muse agent access stay. Retire the public web client and Pushover after the phone takes over.
- For brain dumps, save on the phone first, transcribe and organize automatically, then wait for approval of the proposed tasks. Microphone permission and approval of task creation are separate decisions. Existing direct Muse writes keep their current behavior.
- Use Apple push for server-side reminders so Muse changes take effect while Gust is closed. Keep scheduled email summaries optional, with Muse Ember 1.1 as the requested starting model.
- These choices guide the [iPhone plan](../plans/gust-ios-plan.md). The service consolidation, estimates and cutover steps are proposals. The running system is unchanged.

## 2026-11-07 07:51:49 EST

- Built agent access over MCP so the owner's Meta Muse agent can read and change Gust tasks, subtasks and groups without opening the app. The owner chose per-user tokens from Settings, writes that go straight in (no review queue), and full CRUD on all three. Plan: `docs/plans/muse-mcp-agent-access-plan.md`.
- Hosted MCP inside the existing backend service at `https://api.gustapp.ca/mcp` instead of a separate Railway service. Muse runs in Meta's cloud and needs a public Streamable HTTP endpoint, and running in the backend reuses `TaskService` and `GroupService`, so validation, timezone, recurrence and reminder rules match the app. No new service, domain, Dockerfile or cron. The server flag `MCP_SERVER_ENABLED` (default false) is the rollout gate, because Railway's GitHub auto-deploy ships backend and frontend together.
- Routed only `/mcp` and `/.well-known/oauth-protected-resource/mcp` to the SDK app instead of the SDK's documented root mount. A root mount would have replaced every unknown path's 404 with the SDK's plain-text one.
- Tokens are opaque `gust_mcp_` + 43 URL-safe characters, stored only as SHA-256 hashes, shown once, with a required 30/90/365-day expiry and at most 5 active per user. Read only or Read & write. Turning access off revokes every token. Every request rechecks revocation, expiry, the email allowlist and the user's switch. OAuth was not built: Muse custom connectors take a stored credential, and static bearer auth is the smallest surface. Whether Muse sends the bearer header is unverified (about 70% confident); connecting Muse with a read-only token is the first production check.
- Added a third RLS actor (`app.mcp_token_lookup`) whose only power is reading `mcp_access_tokens`, because a token must be resolved before its owner is known. Everything after the lookup runs as the token's user.
- Agent writes never set `needs_review`. Task deletes stay soft (restorable); subtask and group deletes are permanent and marked destructive so Muse asks every time. Hard task delete is not exposed.
- Partial updates merge into the existing full-replace service call, with an explicit `clear` list, because MCP arguments cannot reliably tell "omitted" from "null". If an untouched stored reminder has already passed, `update_task` retries once with it cleared and says so, since Gust rejects past reminders on every save and would otherwise block a plain rename.
- Create tools take an optional `idempotency_key`; the audit row is written in the same transaction as the create, so the unique `(token_id, idempotency_key)` index turns a retry into a replay. `create_tasks` is all or nothing and reports every bad item.
- Rate limits are per token inside each tool (reads 120/min; writes 30/min and 500/day), because every MCP call is a POST. The `mcp` IP scope (300/min) is only a flood gate, since agents share cloud IPs.
- Kept the MCP Host allowlist to the `MCP_PUBLIC_URL` host (plus local hosts outside production) and rejected any browser `Origin`.
- Audit rows hold IDs and codes only and are deleted after 90 days by the daily and weekly digest runs (up to 10,000 rows per run, in batches of 500), shown in Settings as recent agent activity. Rate-limited calls are logged but not audited, and the per-token limit runs before the read-only check, so a looping agent's refused calls stay bounded. A purge failure is logged and never stops the digests. An `idempotency_key` replays until its audit row is purged (90 days), not the 24 hours the plan first said.
- Not exposed to agents: voice or text capture, extraction and the Review queue. The owner scoped agent access to tasks, subtasks and groups; an agent structures tasks itself and writes them directly. Agents clear `needs_review` the same way the app does, by moving the task to another group.

## 2026-10-27 00:37:06 EDT

- Changed bottom sheets from clay to the clear liquid-glass material, at the owner's request after seeing the opaque clay drawer. The nav and the + stay clay; the review bell stays a liquid-glass lens. This supersedes the sheet part of the 2026-10-27 00:22 entry below.
- Kept sheet text readable over the list with a 12px backdrop blur and a 55% (Sage) / 60% (Midnight) tint, and left the cards inside sheets solid. The scrim behind a sheet dropped from 40% plus blur to a plain 20% tint, otherwise the glass only shows a grey wash.
- Refraction on sheets uses a displacement map generated for the sheet's measured size (rounded-rectangle edge, 22px bezel). Maps are cached per size and capped at eight entries so viewport changes cannot grow memory without bound. Like the bell, refraction is Chromium-only; iPhone users get clear frosted glass with the rim. This reverses the earlier "keep refraction to small chrome" limit for sheets: the cost is one filtered backdrop while a sheet is open, accepted for the look the owner asked for.

## 2026-10-27 00:22:00 EDT

- Chose two materials for the mobile chrome that floats over tasks, picked by the owner from eight side-by-side variants (glassmorphism, neumorphism, claymorphism, liquid glass; two takes each) in the Gust Surface Lab artifact: **clay** for bottom sheets, the bottom nav and the + capture button, and **liquid glass ("clear lens")** for the review bell and its count badge.
- Used clay.css (Adrian Bece, MIT) by copying its single `.clay` rule into `styles.css` instead of installing the npm package. The rule is one line, the package was last released in 2022, and copying it lets Gust's own tokens drive it through modifiers (`clay-sheet`, `clay-nav`, `clay-accent`, `clay-accent-sm`). It sits in Tailwind's components layer so radius utilities still win.
- Did not use liquid-glass-react, even though it supports React 19. The component centers itself with a transform and ships pre-made displacement maps sized for a pill, which does not fit a fixed 44px bell. Gust instead generates a lens displacement map for the bell's exact size and applies it as an SVG filter in `backdrop-filter`, porting that library's filter chain (displacement plus a slight red/green/blue split at the rim).
- Accepted that the refraction only renders in Chromium. WebKit, which runs every iOS browser and the installed iPhone PWA, and Gecko ignore SVG filters on backdrops, so the bell shows clear glass with a specular rim there. The filter is attached only when the browser reports Chromium client-hint brands, so other browsers never receive a filter they would mishandle. Limited liquid glass to the bell because refraction over large surfaces is the most expensive effect in the comparison.
- Turned the bottom nav from an edge-to-edge bar into a floating pill above the home indicator, because the clay finish needs visible edges on all sides. The + button moved down to sit 1rem above it.
- Rejected neumorphism: its low-contrast edges fall under WCAG's 3:1 for UI parts, and Gust's white cards scrolling under the chrome break the same-color-canvas illusion it depends on.
- Added an `on-tertiary` token so the review count is dark on the pink badge in Midnight. The old white-on-pink measured about 2.4:1.

## 2026-10-26 22:59:00 EDT

- Revamped the mobile UI around two token-driven themes: light "Sage" (default) and dark "Midnight", modelled on the owner's reference screens. Colors are CSS variables holding RGB channels so Tailwind opacity modifiers work in every palette; the theme is set with `data-theme` on `<html>`.
- Kept desktop's layout and its existing dark look: desktop dark switches to a `classic` palette (the original violet values) instead of Midnight, and the public landing page is pinned to it. Desktop gained only the light theme and a top-bar toggle.
- Stored the theme preference in `localStorage` (`gust_theme`). It is a non-sensitive UI preference; auth state still never touches browser storage.
- Moved capture from a dedicated screen into a bottom sheet opened by the floating + button, which starts recording immediately (voice-first, one tap). Typing is one segment away and is the automatic fallback when the microphone is denied. The sheet can be swiped away while extraction runs; a toast offers to reopen it, and unreviewed tasks remain in Review.
- Made shell sheets URL state (`?sheet=capture|review|account`) so the hardware/browser Back gesture closes them and deep links still work. `/capture` now redirects to `/tasks?sheet=capture`.
- Signed-in phones land on the task home (`/tasks`) instead of the capture screen; non-phones still land on `/desktop`. This reverses the earlier "Capture screen is the launch screen" commitment because capture is now available everywhere in one tap; the owner confirmed the Home landing on 2026-10-26.
- Split review: the capture sheet reviews only the capture just made; every other pending extracted task lives in a Review sheet reached from a bell badge and a home banner. "Approve All" in each place acts on exactly what that place shows.
- Mobile modals take three quarters of the screen as requested; short confirmations (delete, restore) use an auto-height sheet so two buttons do not float in empty space.
- Replaced expand/collapse task cards with always-visible timeline cards (time column, two-line description, chips) plus swipe right to complete and swipe left to delete. One `CheckCircle` control now handles completion, approval, and subtask toggles.

## 2026-10-26 11:00:00 EDT

- Routed Claude Haiku 5.5 extraction through OpenRouter's Anthropic-compatible Messages API instead of a direct Anthropic account, so one existing OpenRouter key and bill cover both transcription and extraction. The `anthropic` SDK is kept (base URL `https://openrouter.ai/api`, key as bearer token), so thinking control, structured outputs, and prompt caching pass through unchanged; verified live.
- Prefer OpenRouter's Anthropic provider with fallbacks allowed. Measured on the same two-task capture: about 1.1 s warm on Anthropic versus 1.45-1.7 s on Azure (OpenRouter's default pick). Fallbacks keep capture working during a provider outage at a latency cost.
- Restored the rule that only HTTP 401 means a bad key: OpenRouter uses 403 for moderation blocks on specific input.
- Known cost: the first request for a new output schema on a provider takes 9-11 s while the grammar compiles; it is then cached for 24 hours. A periodic warm-up call could hide this; not added yet.

## 2026-10-26 10:30:00 EDT

- Switched transcription from a direct Mistral account (Voxtral Mini Transcribe V2) to Voxtral Mini Transcribe 3 through OpenRouter (`mistralai/voxtral-mini-transcribe-3-0`). OpenRouter's `/audio/transcriptions` endpoint takes the same single multipart request, and the existing OpenRouter key and billing cover it, so no new provider account is needed. Transcribe 3 is Mistral's current recorded-file model (released 2026-10-20).
- Verified live before committing: a 4-second synthetic m4a clip transcribed correctly in 440-480 ms. Chrome `webm` uploads were not exercised live; OpenRouter documents `webm` as supported.
- iOS recordings arrive as `audio/mp4`; they are uploaded with an `.m4a` filename (the audio-only MP4 container) because OpenRouter infers format from the extension and documents `m4a`, not `mp4`.

## 2026-10-26 09:45:00 EDT

- Optimized voice capture for latency. Production logs showed a 10-word clip taking 3.4 s to transcribe and 5.4 s to extract, nearly all of it fixed overhead rather than content, so the fixes target round trips, hidden reasoning, and output length rather than model size alone.
- Moved transcription back to Mistral, pinned to Voxtral Mini Transcribe V2 (`voxtral-mini-2602`) instead of `voxtral-mini-latest`: one synchronous request replaces AssemblyAI's upload, submit, 1 s polling, and delete calls. Pinning keeps the alias from silently moving to Voxtral Mini Transcribe 3 (released around 2026-10-20); evaluate that model separately.
- Moved extraction to Claude Haiku 5.5 called directly through the official Anthropic SDK rather than through OpenRouter: it avoids the proxy hop, and the direct API gives exact control over thinking, effort, structured outputs, and prompt caching. Thinking is disabled and effort is `low`; the prior Gemini setup paid for hidden medium reasoning and a written-out two-pass enumeration on every capture.
- Replaced the two-pass enumeration prompt with rules plus three short examples and a compact wire schema (groups referenced by name, optional fields omitted, subtasks as plain strings). The backend maps names to group ids, so ids never enter the prompt. Recall protection now rests on the existing deterministic guarded-intent check and corrective re-extraction instead of a visible enumeration. The prompt now states the weekday numbering (0 = Sunday), which the old prompt left implicit.
- Collapsed extraction retries to one payload retry in `CaptureService` plus one SDK transport retry. The old stack could make up to twelve model calls (3 inner retries x 2 outer x corrective pass), which contradicted the one-bounded-retry rule. Model refusals are not retried.
- Overlapped database work with the provider calls (capture-row insert and group/timezone load during transcription; transcript save during extraction) and returned staged tasks in capture responses, removing a client round trip. Reused provider clients across requests via the app lifespan.
- Kept categorization in the same extraction call. A separate classifier call would add a sequential round trip for a result the single call already produces at negligible extra cost.
- The 0.5 s extraction target depends mostly on output length: with thinking off, a one-task capture is expected near 0.5-1 s and multi-task captures above that. This is not yet measured live; the `extraction_completed` log event now records latency and token usage to check it.

## 2026-10-24 15:25:00 EDT

- Replaced Google OAuth with Supabase email + password sign-in. Gust is a private, allowlisted app with a handful of users, so the Google provider, its client secrets, the redirect/callback flow, and the PKCE verifier cookie were more moving parts than the access model needs. Supabase stays the identity provider, so access/refresh tokens, cookie sessions, JWKS validation, the allowlist, and RLS scoping are unchanged.
- Chose admin-created accounts with no public sign-up (`enable_signup = false`) and admin-only password resets. This avoids exposing a sign-up surface, needing SMTP for confirmation and recovery emails, and building reset pages. An in-app "forgot password" flow can be added later if the user base grows.
- The password grant runs on the backend (`POST /auth/session/login`), not in the browser via supabase-js, so tokens stay in HttpOnly cookies and never reach JavaScript or localStorage.
- Login has no session yet, so it cannot use the CSRF double-submit check. It requires a trusted `Origin`/`Referer` instead, which blocks login CSRF, and it shares the `auth_entry` IP rate limit.
- Collapsed every Supabase `400` from the password grant (wrong password, unknown email, unconfirmed email) into one `401 auth_invalid_credentials` with a generic message, so sign-in does not reveal which accounts exist. The allowlist check runs only after a correct password, so the "not on the user list" message is never shown to someone who does not know the password.
- Existing Google users keep their Supabase user ID. The cutover sets a password on each existing user instead of recreating it, so no Gust data has to move.

## 2026-10-06 18:40:00 EDT

- Moved voice transcription from Mistral Voxtral to AssemblyAI. The requested Universal-3.6 Pro model is streaming-only on AssemblyAI; because Gust records a clip and uploads it, we chose the pre-recorded API with `speech_models = ["universal-3-5-pro", "universal-2"]` (AssemblyAI's recommended pre-recorded default, with Universal-2 covering languages 3.5 Pro does not support) instead of re-architecting capture around real-time streaming. Revisit if live captions become a product goal.
- Delete each AssemblyAI transcript after processing (which also deletes the uploaded audio) to keep the PRD guarantee that raw audio is not retained; cleanup failures are logged but do not fail the user's capture.
- Updated the OpenRouter extraction default to `google/gemini-3.8-flash` (the only Gemini 3.8 variant available; there is no 3.8 Pro), keeping the existing LangChain/OpenRouter structured-output pipeline.
- Accepted a bounded AssemblyAI retention window for one edge case: if an upload succeeds but transcript submission fails (or a still-processing transcript cannot be deleted after a timeout), the audio stays with AssemblyAI until its automatic 2-day `/v2/upload` expiry, because AssemblyAI exposes no delete for bare uploads. Cleanup failures are logged as `transcription_provider_cleanup_failed`.
- Limited OpenRouter "credentials invalid" handling to HTTP 401. OpenRouter also returns 403 for moderation and guardrail blocks on a specific transcript, which must stay an ordinary extraction failure rather than tell the user to contact the administrator.
- Treated exhausted provider credits and rejected credentials as administrator-only failures: they map to `ai_service_quota_exceeded` / `config_invalid` (HTTP 503) with a "contact the administrator" message, skip the extraction retry backoff, and are no longer swallowed by best-effort auto-extraction (which previously made an out-of-credit key look like "no tasks found").

## 2026-08-19 20:45:00 EDT

- Updated default task extraction model to OpenRouter `google/gemini-3.7-flash`, replacing `openai/gpt-5.6-luna`.
- Updated backend settings default, local `.env` and `.env.example`, dev runtime generator script, tech stack documentation, and test assertions while preserving the existing structured-output extraction orchestration and guardrail checks.

## 2026-08-17 10:05:52 EDT

- Standardized single-task Pushover links on Gust's existing URL-backed task preview (`/tasks?group=all&task=<id>`) so notification opens provide the established context, recurrence, checklist, edit/delete, and whole-task completion experience rather than the standalone detail screen.
- Chose dedicated, HTML-safe Pushover formatters instead of deriving pushes from email text. Pushes preserve plain-text line structure for notification banners, use only provider-supported emphasis in the opened client, and truncate at complete task/subtask boundaries within the 1,024-character limit.
- Preserved task-preview query state across authentication and phone/desktop mode mapping rather than introducing a notification-only route or duplicating completion behavior.

## 2026-08-16 19:26:00 EDT

- Routed AI-extracted tasks with past reminder timestamps or dates to review (`needs_review = true`) and cleared their reminder fields (`reminder_at`, `reminder_date`, `reminder_offset_minutes`).
- Avoided scheduling stale, undeliverable reminder records while ensuring the user is explicitly notified in the task list/staging queue to review and pick an appropriate future reminder.

## 2026-08-15 12:00:00 EDT

- Chose Pushover as an optional per-user channel: retained independent email digests, encrypted only Pushover user keys server-side, and use the provider subscription redirect with manual-key fallback.
- Chose one five-minute Railway task cron backed by transactional reminder claims and bounded retries instead of an always-running scheduler. Exact-time reminders are fixed instants; date-only reminders follow the current user timezone and preference time.

## 2026-08-13 19:13:24 EDT

- Standardized voice capture on the real Mistral transcription provider in both local development and production; `GUST_DEV_MODE` now changes local authentication and infrastructure behavior without substituting a mock transcript.
- Kept automated tests provider-independent through dependency-injected fakes, so regression coverage remains deterministic and does not spend provider quota or require external availability.

## 2026-08-13 19:03:11 EDT

- Standardized task extraction on OpenRouter `openai/gpt-5.6-luna` for both local and production environments, replacing the prior environment-specific GPT-5.4 Mini and Gemini defaults.
- Preserved the existing Chat Completions integration, strict JSON-schema structured-output contract, prompt, retry, and validation behavior because GPT-5.6 Luna supports the endpoint and structured outputs required by the extraction workflow.
- Set an explicit Railway production override instead of relying only on the compiled backend fallback; backend deployment `c1334aa6-7daf-497c-b6f1-2bc549b13679` completed successfully and the public health endpoint remained healthy.

## 2026-08-12 12:17:00 EDT

- Reduced the routine local environment to three Docker services: PostgreSQL 17, the FastAPI backend, and the Vite frontend. Supabase CLI, Studio, Inbucket, Storage, Realtime, Analytics, and Edge Runtime are no longer local-development dependencies.
- Kept production authentication unchanged on Supabase Google OAuth, while making `GUST_DEV_MODE=true` select a separate backend-issued signed session for the fixed `local-dev@gust.local` identity.
- Required a local-only secret of at least 32 characters and retained backend cookie storage, access/refresh expiry, allowlist enforcement, CSRF, origin validation, request throttling, and explicit database user scoping; dev mode changes the identity issuer rather than bypassing auth.
- Kept production OAuth lifecycle coverage as a deployed integration concern instead of making every local startup reproduce the managed auth provider.
- Standardized application schema startup on Alembic and a persistent plain-Postgres volume; Supabase SQL remains versioned only for hosted Supabase Auth hooks and hosted-role grant management.
- Seeded the fixed local test user, Inbox, and deterministic dashboard fixture automatically on `make dev` only when that user has no tasks, keeping repeat starts non-destructive while making a fresh database immediately useful for UI testing.

## 2026-07-14 22:32:34 EDT

- Made coverage-aware, no-cache Fallow analysis a required `make check` gate and kept every default dead-code, duplication, cyclomatic, cognitive, CRAP, and unit-size threshold unchanged; the accepted result is zero findings rather than a relaxed baseline.
- Split frontend routes at the router boundary and decomposed page orchestration into explicit controller/view and focused hook/component contracts, reducing the initial production JavaScript entry from roughly 746 KB to 374 KB while preserving the route and query contracts.
- Expanded backend Ruff enforcement to include cyclomatic-complexity and simplification rules, aligned automated modernization with the supported Python 3.12 runtime, and removed obsolete file-wide typing suppressions instead of grandfathering legacy syntax.
- Kept the extraction prompt's line-length exception because its long lines are intentional model input whose whitespace is behaviorally meaningful; all executable Python remains subject to the normal Ruff rules.

## 2026-07-14 21:29:28 EDT

- Kept Fallow's default dead-code, duplication, cyclomatic, cognitive, CRAP, and function-size thresholds unchanged after review showed that broader thresholds would make the remediation report misleading.
- Wired Fallow health scoring to real Istanbul coverage and excluded only test harness files from production complexity scoring, so the committed strict report reflects production code risk rather than test-fixture structure.
- Classified residual clones below either 80 tokens or 10 lines and the remaining legacy JSX orchestration hotspots as visible deferred debt; raw default-threshold results stay committed rather than being suppressed or converted into a false zero-backlog claim.
- Centralized CSRF token enforcement and optimistic status-transition cache updates as shared fail-closed helpers to remove divergent security-sensitive copies across mobile, desktop, and completed-task flows.

## 2026-07-14 10:52:00 EDT

- Strengthened RLS from row-only `user_id` matching to relational ownership checks, so tasks, subtasks, reminders, and staged extracted tasks cannot reference another user's parent rows even if an application-layer scoping regression is introduced.
- Made the RLS migration fail closed on historical cross-owner relationships under a bounded, fixed-order write-blocking lock, and validate new counter checks under weaker PostgreSQL validation locks, avoiding both a preflight race and indefinite deploy blocking.
- Split rate limiting into an IP phase before token parsing or upstream auth work and a user phase after local access-token validation; kept Postgres fixed windows to avoid new infrastructure, with separate bounds for unauthenticated writes and shared-secret internal jobs.
- Standardized production on Python 3.12 with a committed `uv.lock` and frozen Railway installation because the prior Python 3.9 compatibility range forced known-vulnerable dependency versions.
- Retained PKCE verifier binding as the Gust callback-CSRF control and removed unused custom OAuth-state helpers. Supabase social sign-in owns its provider `state` value and does not echo an application-supplied value to Gust, so requiring one at the Gust callback would break Google sign-in.

## 2026-06-21 11:11:00 EDT

- Made the root route session-aware while keeping the PWA manifest `start_url` at `/`, so signed-out and incognito launches still show the public landing page while signed-in launches continue into the app.
- Kept `/capture` as the successful Google OAuth callback destination, and moved blocked or allowlist-failed callbacks to `/?auth_error=email_not_allowed` so unsuccessful sign-in attempts return to the landing page with a sanitized notice.
- Preserved the separation between the cinematic landing route and the protected app shells by adding a lightweight root session gate that uses the backend session endpoint rather than browser-readable auth storage.

## 2026-06-04 12:23:40 EDT

- Changed the PWA `start_url` from `/capture` to `/` so installed, remembered, or shortcut-style app launches land on the public Gust entry before any protected-route auth redirect.
- Kept `/capture` as the authenticated mobile product entry once a user intentionally enters the app, but stopped using it as the manifest launch URL because signed-out browser state made normal site visits look like an automatic login redirect.
- Preserved fail-closed rendering for a missing request-access email while fixing the Railway build path to expose `VITE_ADMIN_EMAIL` to Vite, so production can render the configured mail link without hardcoding the address into source.

## 2026-06-03 17:19:00 EDT

- Reassigned route ownership so `/` is now a public landing page, `/capture` is the protected mobile app entry, `/login` remains the auth screen, and `/desktop` remains the protected desktop shell.
- Kept the PWA scope at `/` but changed `start_url` to `/capture`, so installed Gust still launches directly into capture while the website root can serve public marketing content.
- Implemented the landing experience as a dedicated route with GSAP/`ScrollTrigger` instead of reusing `AppShell`, keeping cinematic public-page behavior separate from session-gated product flows and allowing reduced-capability environments to render usable static content.

## 2026-04-29 00:00:00 EDT

- Added `/desktop` as an explicit desktop mission-control route instead of auto-redirecting large screens, preserving the capture-first mobile launch contract at `/`.
- Split desktop layout into a dedicated `DesktopShell` rather than stretching the mobile `AppShell`, because the desktop experience needs persistent left navigation, denser task surfaces, and group drill-downs without compromising mobile ergonomics.
- Kept first-pass desktop analytics client-derived from existing user-scoped task/group endpoints, deferring backend analytics/search/filter endpoints until data volume proves they are necessary.

## 2026-04-03 02:06:00 EDT

- Optimized task loading performance across the full stack to address 2+ second load times with 10+ tasks.
- Backend: added composite partial index `idx_tasks_list_pagination(user_id, status, created_at DESC, id DESC) WHERE deleted_at IS NULL` (migration 0014) to support efficient cursor-based pagination for task list queries.
- Backend: replaced O(n) correlated scalar subquery for subtask counting with a single LEFT JOIN against a pre-aggregated subquery in `list_tasks()`, eliminating per-row subquery executions.
- Backend: changed group lookup in `TaskService.list_tasks()` from fetching ALL user groups to batch-fetching only the groups actually referenced by returned tasks via new `get_groups_by_ids()` repository function.
- Frontend: memoized date calculations (`buildDueLabel`, `buildDueTone`) and formatting functions (`formatRecurrenceLabel`, `formatSubtaskLabel`) in `OpenTaskCard` using `useMemo` to prevent redundant computation on re-renders.
- Frontend: wrapped `OpenTaskCard` with `React.memo` to prevent unnecessary re-renders when props haven't changed.
- Frontend: replaced full DOM rendering of all task cards with window virtualization using `@tanstack/react-virtual`, rendering only ~10-15 visible cards plus overscan instead of 50+.
- Frontend: reduced query invalidation scope in `TasksRoute.tsx` from 6+ queries to 5 targeted queries, removing unnecessary completed-list invalidations after open-task actions.
- Frontend: added skeleton loading states to `AllTasksView` for better perceived performance during initial load.
- Frontend: configured stale-while-revalidate caching (`staleTime: 30s`, `gcTime: 5m`) on both the infinite all-tasks query and the per-group task query to show cached data while fetching fresh data in background.

## 2026-04-02 21:26:00 EDT

- Added yearly recurrence support with a new `recurrence_month` column on both `tasks` and `extracted_tasks` tables, extending the existing `ck_tasks_recurrence_shape` check constraint to require `month` and `day_of_month` together for `yearly` frequency while keeping `weekday` null.
- Yearly recurrence advances by exactly one calendar year from the completed/deleted occurrence date, clamping the day to the last day of the target month (e.g., Feb 29 → Feb 28 in non-leap years) via `calendar.monthrange`.
- The extraction prompt was extended with yearly signal words ("every year", "yearly", "annually", named holidays, tax day, etc.) so the AI can produce `frequency: "yearly"` with `month` and `day_of_month` from voice/text capture.
- Frontend forms (`TaskFormFields`, `TaskForm`, `EditExtractedTaskModal`) were extended with a month dropdown (1–12) alongside the existing day-of-month input for yearly recurrence, following the same conditional rendering pattern as weekly/monthly.
- A critical bug was found and fixed during review: the staging service's `RecurrenceInput` construction was missing the `month` field, which would have caused all yearly tasks from AI extraction to fail validation and be silently dropped.

## 2026-03-28 20:15:00 EDT

- Split deployed database connectivity into two explicit roles: `DATABASE_URL` remains the least-privilege runtime connection, while Alembic now prefers `MIGRATION_DATABASE_URL` for privileged DDL-bearing migrations.
- Made Railway production backend predeploy fail closed when `MIGRATION_DATABASE_URL` is missing, because privilege errors during `alembic upgrade head` are an avoidable configuration failure rather than a runtime surprise.
- Kept local and simpler environments backward-compatible by letting Alembic fall back to `DATABASE_URL` when no separate migration connection is configured.

## 2026-03-28 18:58:01 EDT

- Chose Postgres-backed fixed-window rate limiting as the shared abuse-control path for auth, capture, and general API routes, instead of adding Redis or a CAPTCHA-first flow, so Gust can harden expensive LLM/transcription paths without adding significant user friction or extra infrastructure.
- Added a second backend-owned OAuth `state` cookie check on top of PKCE and paired all unsafe cookie-authenticated methods with same-origin `Origin`/`Referer` validation, because CSRF protection alone was not enough for the tightened browser-session threat model.
- Standardized security hardening around typed input boundaries and redacted operational logging: plain-text fields are normalized and size-bounded at the backend edge, audio uploads are MIME/size-checked before provider calls, and logs keep only sanitized metadata rather than transcript or provider payload content.

## 2026-03-28 17:11:54 EDT

- Chose a dual-layer Google auth allowlist for private access: a Supabase `before_user_created` hook to stop unauthorized `auth.users` creation plus a backend allowlist check on callback and refresh/session resolution so previously-created but now-removed emails still lose access.
- Kept the allowlist as a data-only `public.allowed_users` table with lowercase-trim normalization and no admin UI, so future user additions/removals require SQL only and no code redeploy.
- Treated the allowlist hook as Supabase-managed auth SQL versioned under `supabase/`, while still keeping Alembic as the sole owner of the main Gust application schema.

## 2026-03-28 14:21:00 EDT

- Kept Gust performance work centered on in-memory TanStack Query caching and optimistic cache reconciliation, while continuing to avoid persistent/browser-runtime caching for authenticated task payloads.
- Made `Server-Timing` and structured request timing mandatory on the hot task/capture/session endpoints so frontend-perceived latency and backend-request latency can be compared directly in production.
- Deferred the more complex ranked-query and all-tasks pagination edge-case work behind instrumentation, but still replaced the highest-value backend anti-patterns first: per-request engine construction and per-capture `approve_all` transaction churn.

## 2026-03-28 08:14:00 EDT

- Completed the hosted RLS rollout only after switching the Railway backend runtime off the Supabase `postgres` role, because `postgres` had `BYPASSRLS` and would have silently ignored the new policies.
- Standardized the production application connection on the dedicated login role `gust_app_runtime`, using the Supabase pooler username format `gust_app_runtime.<project-ref>` rather than the bare role name, because the pooler rejected the bare login with `Tenant or user not found`.
- Kept hosted schema changes on Alembic and left the backend predeploy command as `alembic upgrade head`, while treating the runtime-role cutover as a separate production configuration step from the schema migration itself.

## 2026-03-28 07:24:15 EDT

- Enabled and forced Postgres row-level security on all user-owned Gust tables, but kept explicit backend `user_id` filters as the primary correctness path instead of shifting authorization entirely into policies.
- Standardized backend transaction actor context on `app.current_user_id` for authenticated API work and `app.internal_job = true` for digest/cleanup jobs so direct Postgres access remains compatible with RLS.
- Added an explicit production verification rule that the runtime `DATABASE_URL` role must not have `BYPASSRLS`; privileged/admin database access is reserved for migrations and other intentionally trusted maintenance work.

## 2026-03-27 20:05:00 EDT

- Standardized transient user-action feedback on a shared bottom-stacked notification system mounted above routing so notices survive navigation and always render above floating controls like the Tasks FAB.
- Moved undo for task completion and deletion into actionable notifications instead of keeping route-local bottom bars, preserving the product’s visible undo path while allowing multiple pending actions to stack.
- Kept longer-lived workflow panels such as capture summaries and PWA update/install cards inline, but upgraded remaining inline error/validation surfaces to use filled high-contrast containers instead of faint outline-first treatments.

## 2026-03-26 23:54:10 EDT

- Standardized the live production web origins on `https://gustapp.ca` for the frontend and `https://api.gustapp.ca` for the backend after the user attached those Railway custom domains, and dropped the temporary Railway-generated domains from the hosted Supabase auth redirect config.
- Kept Supabase Auth on the provider subdomain `https://tjsmovitybbzgvqtiujr.supabase.co` because the current project plan does not support the `auth.gustapp.ca` custom-domain add-on.
- Configured hosted Google auth through Supabase using the production Google OAuth client and kept the backend callback on `https://api.gustapp.ca/auth/session/callback`, with secure cookies scoped to `.gustapp.ca`.

## 2026-03-26 22:39:24 EDT

- Kept the production backend on Railway service-generated hostname `https://backend-production-496e.up.railway.app` and pointed the cron callers there until `api.gustapp.ca` can be attached, instead of blocking backend/cron bring-up on custom-domain setup.
- Switched Railway production deploys for `frontend/` and `backend/` to explicit production-only Dockerfiles so hosted builds no longer depend on the dev Dockerfiles already present in those directories.
- Treated hosted Supabase database schema ownership as Alembic-only and executed `alembic upgrade head` against the Supabase pooler connection string (`postgres.<ref>@aws-1-ca-central-1.pooler.supabase.com`) after the direct `db.<ref>.supabase.co` hostname failed to resolve from this environment.
- Stopped `supabase config push` before applying hosted auth changes because enabling Google without real `SUPABASE_AUTH_EXTERNAL_GOOGLE_CLIENT_ID` and `SUPABASE_AUTH_EXTERNAL_GOOGLE_SECRET` would have published a broken provider configuration.
- Recorded the hosted rollout as partially complete rather than done because three external blockers remain outside repo code: Railway custom-domain CLI authorization failures, Supabase custom-domain add-on requirements, and missing Google OAuth client credentials.

## 2026-03-27 14:25:00 EDT

- Replaced per-task reminder email delivery with exactly two digest modes (`daily`, `weekly`) executed through the existing internal backend job route using explicit `mode` selection.
- Kept Railway scheduling split into two cron services (`digest-daily-cron`, `digest-weekly-cron`) as configuration-only callers and rejected a separate cron microservice/container codebase.
- Chose fixed Eastern (`America/New_York`) as the digest period window basis for all users, with manual UTC cron schedule updates at DST transitions captured in the migration runbook.
- Added `digest_dispatches` as the idempotency/audit source of truth per `user + digest_type + period` and cancelled legacy `reminders` rows in `pending/claimed` during migration cutover.

## 2026-03-27 09:40:00 EDT

- Switched frontend auth entry to a dedicated `/login` route and made the main app shell hard-redirect signed-out users there instead of rendering inline session-required states on protected pages.
- Added an authenticated top-right account avatar menu with `Completed Tasks` (all-groups view), `Desktop Mode` placeholder routing, and `Logout`.
- Chose logout-time TanStack Query cache clearing as the client-side isolation boundary so account switches never reuse prior-user cached groups/tasks.
- Enabled local Supabase Google OAuth wiring through Makefile-managed runtime env propagation, while keeping the backend-mediated local test-account sign-in as a dev fallback.

## 2026-03-26 19:59:56 EDT

- Finalized PWA install UX around a persistent app-shell header CTA when install is available, with iPhone-specific fallback instructions when the browser does not expose `beforeinstallprompt`.
- Finalized service-worker updates around an explicit in-app `Update` prompt that reloads only after user confirmation, instead of silent activation.
- Standardized the production PWA asset set on generated PNG icons for Android, maskable installs, and Apple touch icon support while keeping caching limited to app-shell/static assets only.

## 2026-03-25 00:58:00 EDT

- Updated recurring reopen/restore lifecycle semantics to be conditional: keep recurrence when the expected generated undo-target open occurrence is present, otherwise detach to a single non-recurring instance.
- Kept conflict behavior fail-closed when another open occurrence exists but does not match the expected undo-target occurrence.
- Chose UI-only suppression for historical duplicate completed rows caused by prior recurring lifecycle regressions, avoiding backend data mutation.

## 2026-03-25 00:10:00 EDT

- Added explicit recurring delete scope at the task API and UI layers: `Delete this occurrence` and `Delete this and future`.
- Chose due-date-based recurrence advancement for occurrence delete (instead of delete-time-based), with generation only when no other open occurrence exists in the series.
- Kept completion as a single action that still generates the next occurrence, and added a dedicated per-group Completed Tasks page with reopen-to-To-do behavior.

## 2026-03-22 22:52:00 EDT

- Switched the OpenRouter extraction default from `openai/gpt-4.1-mini` to `openai/gpt-5.4-mini` after validating that the current route supports structured outputs with the normalized strict schema used by capture submit.

## 2026-03-22 22:37:00 EDT

- Reverted the OpenRouter extraction default from `minimax/minimax-m2.7` to `openai/gpt-4.1-mini` and added strict-schema normalization because the Minimax route advertised `response_format` support but still returned fenced, schema-invalid payloads for capture extraction.

## 2026-03-22 22:23:10 EDT

- Reverted the Mistral transcription default from the invalid `voxtral-mini-transcribe-26-02` identifier to the official `voxtral-mini-latest` alias so `/captures/voice` stays aligned with the published provider model IDs.

## 2026-03-22 22:10:28 EDT

- Switched the default transcription model to Mistral `voxtral-mini-transcribe-26-02` while keeping the existing backend-owned multipart transcription flow and no-raw-audio retention behavior unchanged.
- Switched the default extraction model to OpenRouter `minimax/minimax-m2.7` and kept strict JSON-schema response enforcement in place because the live OpenRouter model metadata advertises `response_format` support.

## 2026-03-22 17:48:11 EDT

- Kept the Phase 4 scheduler on the existing `POST /internal/reminders/run` HTTP route and protected it with a shared-secret header instead of introducing a separate CLI entrypoint or unauthenticated private route.
- Classified reminder delivery failures into retryable versus terminal outcomes, with transient transport/provider issues requeued to `pending` and terminal provider rejections recorded as `failed`.
- Made recurrence generation completion-based in the user's timezone, with monthly rules persisting the generated occurrence day-of-month after month-end clamping and duplicate-series guards preventing extra open occurrences.
- Changed `tasks.capture_id` to use `ON DELETE SET NULL` so bounded capture-retention cleanup can hard-delete expired captures without deleting long-lived task rows.

## 2026-03-22 16:52:45 EDT

- Kept the primary shell limited to `Capture` and `Tasks`, and moved group management into a full-screen Tasks-adjacent route instead of adding a third primary tab.
- Standardized `due_soon` on tasks due today through the next 3 calendar days in the user's timezone, with server-side bucket assignment and sorting treated as authoritative.
- Chose snackbar undo for both task completion and task deletion in Phase 3, backed by explicit reopen and restore endpoints, instead of adding a completed-task browser in this phase.

## 2026-03-22 19:05:00 EDT

- Added `tasks.reminder_at` in Phase 2 and treated it as the canonical task-level reminder timestamp, while keeping `reminder_offset_minutes` for recurrence inheritance rather than trying to overload the offset field for absolute capture-time reminder writes.
- Kept Phase 2 extraction synchronous behind the capture submit endpoint so voice/text capture, transcript review, and task creation stay in one bounded user flow without introducing polling or background orchestration early.
- Split capture integrations into a backend orchestration service plus separate transcription and extraction clients so provider failures can be tested independently and routes stay narrow.
- Chose separate review for both voice and text capture, with same-recording voice retry kept in memory on the client rather than persisting raw audio server-side.

## 2026-03-22 16:42:00 EDT

- Implemented Phase 1 auth around backend-owned Supabase PKCE callback handling, secure cookie session storage, request-time JWT validation, and explicit CSRF enforcement instead of relying on browser-managed Supabase sessions.
- Standardized first-login timezone bootstrap on `UTC` until the frontend reports the browser timezone, while keeping the persisted timezone required and user-updatable through the backend session API.
- Landed the first substantive Alembic revision as `0002_phase1_core_backend` and moved the backend startup revision check default to that revision.
- Kept Phase 1 API surface intentionally narrow around `auth/session` behavior and core repositories, leaving task/group CRUD shape decisions for the later product phases that define those contracts.

## 2026-03-22 12:37:17 EDT

- Executed Phase 0 as a true foundation pass and stopped at documented contracts, scaffolds, local-dev plumbing, and baseline checks rather than pulling Phase 1 product behavior forward.
- Chose a no-op Alembic baseline revision in Phase 0 so startup version checks and CI can validate migration wiring before the first substantive schema migration lands in Phase 1.
- Standardized the v1 schema on a dedicated `reminders` table plus typed recurrence columns on `tasks`, instead of inline-only reminder state or JSON-heavy recurrence blobs.
- Enforced group-name uniqueness per user at the schema-contract level to keep extractor `group_name` resolution deterministic.
- Kept local dev aligned to the committed stack by using local Supabase CLI services plus Dockerized frontend/backend app containers, while leaving application auth behavior fail-closed and un-bypassed.

## 2026-03-22 11:45:55 EDT

- Standardized local testing guidance around an explicit env-file dev-mode flag and a Makefile-managed Docker stack instead of ad-hoc use of hosted production services.
- Explicitly prohibited local testing from connecting to production Supabase Auth or the production Supabase database.
- Relaxed bookkeeping rules so `docs/build-plan.md` remains mandatory after every task, while `docs/decisions-made/` and `docs/task-output/` are updated only for major decisions or major tasks.
- Standardized decision-log file naming on `decisions-made-<n>.md` and required rollover to the next numbered file once the current one grows beyond roughly 1000 lines.

## 2026-03-22 11:36:38 EDT

- Rewrote the root, `frontend/`, and `backend/` `AGENTS.md` files to describe Gust instead of DeepPatient.
- Standardized instruction-file references on the current Gust source documents: `PRD-Gust.md`, `Tech-Stack-Gust.md`, `Design.md`, `database_schema.md`, `backend-database-migration-runbook.md`, `build-plan.md`, `decisions-made/`, and `task-output/`.
- Kept the instruction files prescriptive at the contract/behavior level and explicitly avoided inventing code paths for frontend/backend modules that do not exist yet.
- Preserved strict task bookkeeping in the root instructions so documentation changes still require build-plan, decision-log, and task-output updates.
- Removed stale references to RBAC-focused behavior, evaluation contracts, JWT duration policy, and nonexistent schema/auth/ERD files carried over from the previous app.

## 2026-03-22 11:24:35 EDT

- Rewrote `docs/PRD-Gust.md` and `docs/Tech-Stack-Gust.md` as implementation-grade specs instead of aspirational notes.
- Standardized Inbox as a required per-user system group and rejected `NULL` as the product representation for “unassigned.”
- Standardized auth on secure cookie sessions and explicitly rejected browser localStorage token storage.
- Standardized backend data access on explicit user-scoped queries and rejected reliance on implicit Supabase RLS behavior for correctness.
- Narrowed recurrence for v1 to daily, weekly, and monthly presets and moved custom intervals/exceptions out of scope.
- Required reminder idempotency and best-effort reminder timing instead of minute-exact guarantees.
- Removed LangChain from the initial stack in favor of thin provider adapters with structured-output validation.
