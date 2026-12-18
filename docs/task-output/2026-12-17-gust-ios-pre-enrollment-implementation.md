# Gust iOS Pre-Enrollment Implementation

**Date:** 2026-12-17
**Plan:** [docs/plans/gust-ios-plan.md](../plans/gust-ios-plan.md)
**Scope:** Everything buildable and locally verifiable while waiting for Apple Developer enrollment confirmation. Production services, DNS, and legacy web/Pushover code remain active and untouched until a signed iPhone build completes real-device verification.

## What Was Built

### 1. Capacitor iOS App Shell & Native Swift Modules
- Added Capacitor iOS project under `frontend/ios/` (`ca.gustapp.ios`, `frontend/capacitor.config.json`) and dedicated `ios` Vite build mode (`npm --prefix frontend run sync:ios`) that strips Google Fonts imports, service worker/PWA registration, desktop routes, and the public landing page.
- **`GustRecorder.swift`:** File-first `AVAudioEngine` recorder writing 4-second `.caf` checkpoints into backup-excluded, file-protected app storage (`completeUntilFirstUserAuthentication`), assembling verified M4A files (respecting the 10 MiB limit and preserving oversized/interrupted drafts for export), RMS audio metering, elapsed sample timing, local playback, and owner-scoped storage byte reporting.
- **`GustTransport.swift` & `GustBackgroundUpload.swift`:** Device-only Keychain cookie/CSRF store (zero tokens in JavaScript/WebView), explicit route/method allowlist, fixed `Origin: capacitor://localhost`, no off-host redirects, and background `URLSession` file uploads wired to `AppDelegate.handleEventsForBackgroundURLSession`.
- **`GustPlugin.swift` & `AppDelegate.swift`:** Capacitor bridge for recording, offline Face ID/passcode unlock (`LocalAuthentication`), draft export (`UIActivityViewController`), APNs permission/token registration, and deep-link handoff from tapped alerts (`task_id` → `/tasks?group=all&task=...`).

### 2. Mobile UI, Offline Recovery, and Settings
- **`CaptureSheet.tsx`, `useCaptureController.ts`, `useNativeRecorder.ts`, `OfflineCapture.tsx`:** Native recorder integration with real mic levels, Stop & Save haptic confirmation, Saved recordings recovery list (Process / Use saved audio / Play / Export / Discard), editable transcript re-extraction in Review, and offline capture/unlock screen when disconnected.
- **`AIAndVoiceSettings.tsx`:** Per-account allowlisted model selectors for Dictation (OpenRouter Voxtral / ElevenLabs Scribe v2), Task extraction (Claude / gated Muse Ember 1.1), Group assignment (Extractor / TypeSafe Jev 1.14), Email summary (Muse Ember 1.1 / Claude / Formatted task list), and unresolved local draft storage usage.
- **`AppleNotificationSettings.tsx`:** iPhone APNs connect/status UI, independent task/daily/weekly switches, lock-screen task-title privacy toggle, date-only reminder time picker, test alert button, and Settings shortcut when denied.

### 3. Backend Schema, AI Providers, APNs, Email Briefs, and Combined Worker
- **Migration `0021_ios_capture_delivery` (`backend/alembic/versions/0021_ios_capture_delivery.py`):**
  - `captures`: `client_capture_id`, `payload_fingerprint`, `ai_selection`, `processing_finished`, unique `(user_id, client_capture_id)`.
  - `digest_dispatches`: `retry_payload` JSON column and `"apple"` channel support.
  - `ai_preferences` & `apple_installations`: new tables with forced Postgres RLS (`ai_preferences_actor_rls`, `apple_installations_actor_rls`) and least-privilege `gust_app_runtime` grants. Updated `scripts/prod/check-postgres-rls.py` to verify both tables plus `notification_preferences`.
- **Idempotent Capture & Retention (`backend/app/services/capture.py`, `repositories.py`, `staging.py`):** Atomic client-ID reservation before paid AI work, SHA-256 fingerprint conflict check, recording-date timezone interpretation for delayed uploads, PRD-aligned 0.80 / 0.10-tie confidence routing, safe transcript re-extraction preserving prior proposals until replacements validate, and retention cleanup that nulls expired transcripts after 7 days without cascade-deleting pending Review proposals.
- **AI Providers (`transcription.py`, `openrouter_models.py`, `model_preferences.py`, `ai_settings.py`):** Direct ElevenLabs Scribe v2 transcription, OpenRouter TypeSafe Jev 1.14 Decisions API group classification with bounded calls and Inbox fallback, and Muse Ember 1.1 extraction/email highlights.
- **APNs & Combined Scheduled Worker (`apple_push.py`, `routes/apple_push.py`, `digest_email.py`, `reminders.py`, `run_reminders.py`, `railway.task-reminder-cron.json`):**
  - HTTP/2 JWT APNs sender with sandbox/production environment support, short expiry, collapse IDs, invalid-token cleanup, and logout unbinding.
  - `disconnect_pushover` now reconciles reminders through the shared Apple-or-Pushover check so disconnecting Pushover does not cancel active Apple Push alerts.
  - Redesigned light/dark-mode-aware daily and weekly email briefs with grounded Muse Ember 1.1 highlights (validated task indices, escaped markup, zero remote logos or retired web links) and 3-hour retry payload snapshots.
  - Combined `--mode scheduled` worker gated behind `COMBINED_WORKER_ENABLED` (default `false`): runs task reminders, Eastern-time daily (8:30–10:30 AM) and Sunday weekly (9:00–11:00 AM) digests, and daily 4 AM Eastern retention cleanup independently.

## Gated on Apple Developer Enrollment Confirmation
1. Signed physical iPhone build with stable bundle ID (`ca.gustapp.ios`), Push Notifications entitlement, and lock-screen 30-second recording verification.
2. Live APNs `.p8` key provisioning (`APNS_TEAM_ID`, `APNS_KEY_ID`, `APNS_PRIVATE_KEY`, `APNS_TOKEN_ENCRYPTION_KEY`) and real device push delivery (including a Muse MCP reminder change while Gust is closed).
3. Production cutover: deploy compatible backend/worker (`COMBINED_WORKER_ENABLED=false`), run `check-postgres-rls.py`, verify signed iPhone + APNs test alert, then flip `COMBINED_WORKER_ENABLED=true` and disable `digest-daily-cron` and `digest-weekly-cron`.
4. After observing one live daily brief and one Sunday weekly summary: retire Cloudflare Pages, Railway `frontend`, Pushover code/credentials, desktop routes, and PWA/web-only files.
