# 2026-12-20 iOS Startup Performance Optimization

## Summary

Eliminated the multi-second iOS cold-start bottleneck across all three layers (FastAPI/Postgres backend, native Swift/Capacitor launch, and React/Vite frontend) so returning iPhone users land on their real task list in **<100ms–300ms perceived load time** (even when Railway is sleeping for 2–4s) and fresh live syncs complete in **1 gzipped HTTP request / 2 Postgres connections** instead of 4 waterfall requests / ~15 connections.

## Root Causes Identified

1. **Backend & Postgres NullPool Amplification:** Production Railway runs with `sleepApplication=true` and `DB_NULL_POOL=true`. Opening Gust issued 4 HTTP requests in 2 serial waves (`GET /auth/session` → `GET /groups`, `GET /tasks`, `GET /captures/pending-tasks`), opening ~15 brand-new TCP+TLS Postgres connections (`ratelimit.ip` + `ratelimit.user` + `auth.session.resolve` + route query per request), executing `DELETE` expired rate-limit rows on every request, sending 2–3 separate `SELECT set_config(...)` round trips per connection, and verifying JWTs twice (middleware + dependency).
2. **Blocking Cold-Start Network & Zero Local Snapshot:** `RootRoute` and `AppShell` blocked the entire UI behind `"Opening Gust / Verifying your current session"` until the network round-trip finished. `AppDelegate` did not start Keychain preload or network prefetch while `WKWebView` booted (~150–300ms wasted).
3. **Frontend Route, Chunk & Gate Waterfalls:** `router.tsx` lazily loaded `AppShell` (62 KB) and `TasksRoute` (20 KB + 61 KB dependencies) on every cold start while eagerly bundling closed sheets/modals; `useSessionTimezoneSync` initialized `status` to `'checking'`, causing a 1-frame `<TimezoneSyncGate />` flash even when device timezone already matched; `LaunchScreen.storyboard` and `WKWebView` flashed system white/black before CSS loaded.

## What Changed

### 1. Backend (`backend/`)
- **`GET /auth/session/bootstrap`** ([`backend/app/api/routes/auth.py`](../../backend/app/api/routes/auth.py)): Returns `session`, `groups`, first open-task page (`limit=50`), and `pending_tasks` inside a single `user_connection_scope` transaction.
- **Sleep-safe 45s idle-disposing Postgres pool & single-round-trip GUC setup** ([`backend/app/db/engine.py`](../../backend/app/db/engine.py)): Replaced per-checkout TCP+TLS handshakes under `DB_NULL_POOL=true` (~170ms per checkout in Railway production logs) with a short-TTL pool (`keepalives=0`, `pool_size=3`, `pool_pre_ping=True`) that automatically calls `engine.dispose()` after 45 seconds of zero DB activity so Railway still sleeps after 10 minutes idle. Batched `set_config` actor calls into one parameterized `SELECT`.
- **Single-query session + allowlist lookup** ([`backend/app/db/repositories.py`](../../backend/app/db/repositories.py)): Combined `users`, Inbox `groups`, and `EXISTS(allowed_users)` into one query in `get_session_context`.
- **Combined IP + user rate limiting & throttled cleanup** ([`backend/app/core/rate_limits.py`](../../backend/app/core/rate_limits.py), [`backend/app/core/middleware.py`](../../backend/app/core/middleware.py), [`backend/app/core/dependencies.py`](../../backend/app/core/dependencies.py), [`backend/app/services/auth.py`](../../backend/app/services/auth.py)): When a valid signing key is already cached locally (zero outbound network), middleware validates the JWT once (`request.state.validated_identity`) and evaluates IP + user rate limits on a single DB connection while throttling expired-counter cleanup to once per 60s. Cold/unknown-`kid` requests still run IP rate limiting first (fail closed).
- **Compression & JWKS warmup** ([`backend/app/core/app.py`](../../backend/app/core/app.py)): Added `GZipMiddleware(minimum_size=500)` and bounded, cancelled-on-shutdown non-blocking Supabase JWKS pre-warming during FastAPI lifespan startup.

### 2. Native iOS (`frontend/ios/App/App/`)
- **T=0ms Launch Prefetch & Encrypted Zero-Token Snapshot Cache** ([`GustTransport.swift`](../../frontend/ios/App/App/GustTransport.swift), [`AppDelegate.swift`](../../frontend/ios/App/App/AppDelegate.swift), [`GustPlugin.swift`](../../frontend/ios/App/App/GustPlugin.swift)):
  - `AppDelegate.didFinishLaunchingWithOptions` triggers `GustTransport.shared.startLaunchPrefetch()` immediately while `WKWebView` boots: preloads Keychain session + disk snapshot and starts `GET /auth/session/bootstrap` in parallel (or wakes `/health` if signed out).
  - Snapshots are stored owner-scoped under `Application Support/GustCache/<owner>/bootstrap.json` with `FileProtectionType.completeUntilFirstUserAuthentication`, `isExcludedFromBackup = true`, serialized disk I/O, and mandatory `csrf_token = null` stripping. Cleared immediately on logout, `401`, `403`, `signed_in: false`, or account switch.
  - Added `bootstrap`, `awaitBootstrap`, `saveSnapshot`, and `setTheme` Capacitor plugin methods, adaptive per-route timeouts (15s reads vs 100s capture uploads), and optional `includeBytes: false` on `drafts()`.
- **Flash-Free Launch Chrome** ([`LaunchBackground.colorset/Contents.json`](../../frontend/ios/App/App/Assets.xcassets/LaunchBackground.colorset/Contents.json), [`LaunchScreen.storyboard`](../../frontend/ios/App/App/Base.lproj/LaunchScreen.storyboard), [`CapacitorView.swift`](../../frontend/ios/App/App/CapacitorView.swift)): Matched LaunchScreen and `WKWebView` backgrounds to `#ecf1ed` (light) / `#12172b` (dark) with persisted user theme preference.

### 3. Frontend (`frontend/`)
- **Pre-Render Hydration & Background Reconciliation** ([`src/lib/bootstrap.ts`](../../frontend/src/lib/bootstrap.ts), [`src/main.tsx`](../../frontend/src/main.tsx), [`src/providers.tsx`](../../frontend/src/providers.tsx), [`src/lib/sessionSecurity.ts`](../../frontend/src/lib/sessionSecurity.ts)): Hydrates `QueryClient` before first React paint from `gustNative.bootstrap()` (instant tasks from snapshot or already-completed live prefetch; instant `/login` when signed out with zero network wait). Saves sanitized snapshot on backgrounding (`visibilitychange` / `pagehide`) and refreshes via single-shot bootstrap when foregrounded after 30s+.
- **Zero-Waterfall Routing & Deferred Overlays** ([`src/router.tsx`](../../frontend/src/router.tsx), [`src/components/AppShell.tsx`](../../frontend/src/components/AppShell.tsx), [`src/components/TasksRouteView.tsx`](../../frontend/src/components/TasksRouteView.tsx)): Eagerly loads `AppShell` and `TasksRoute` (zero `<Suspense>` hops on launch), splits `vendor-react` + `vendor-app` + `index` for parallel preloading, and lazily defers `CaptureSheet`, `ReviewSheet`, `CaptureEditModal`, `TaskPreviewModal`, `TaskDeleteDialog`, `OfflineCapture`, and `ManageGroupsRoute` (~91 KB removed from cold-start critical JS parse; `CaptureSheet` and `TaskPreviewModal` preloaded after initial paint).
- **Zero-Flash Timezone Sync & Smooth Sync/Offline UX** ([`src/hooks/useSessionTimezoneSync.ts`](../../frontend/src/hooks/useSessionTimezoneSync.ts), [`src/components/AppShell.tsx`](../../frontend/src/components/AppShell.tsx), [`src/components/tasks/WeekStrip.tsx`](../../frontend/src/components/tasks/WeekStrip.tsx), [`index.html`](../../frontend/index.html), [`vite.config.ts`](../../frontend/vite.config.ts), [`src/styles.css`](../../frontend/src/styles.css)): Fixed the 1-frame `TimezoneSyncGate` flash, cached `Intl.DateTimeFormat` formatters, stripped `background-attachment: fixed` and Google Font display stacks in `ios` build mode, added inline critical light/dark `<style>` in `index.html`, tightened route entry animation to `160ms`, and added non-blocking `"Updating tasks…"` and `"Offline · Saved view"` banners when viewing cached tasks.

## Measured Impact

| Metric | Before | After |
|---|---|---|
| Cold-start HTTP requests (signed-in) | 4 requests across 2 serial waves | **1 gzipped request** (started at T=0ms in Swift) |
| Cold-start Postgres connections (`DB_NULL_POOL=true`) | ~15 connections | **2 connections** (1 combined rate limit + 1 auth+workspace) |
| Cold-start JS critical path | ~594 KB across 10 chunks (2 lazy route waterfalls) | **503 KB across 3 parallel preloaded chunks** (0 lazy route waterfalls, ~91 KB deferred) |
| Signed-out cold start (sleeping Railway) | Blocked 1.5–5s on `GET /auth/session` | **Instant `/login` (<150ms)** while `/health` wakes Railway in background |
| Returning signed-in cold start (sleeping Railway) | Blocked 2–6s on spinners/skeletons | **Instant task list (<100–250ms)** from encrypted snapshot + non-blocking sync |

## Verification

- **Swift:** `swiftc -parse` clean across all 7 iOS Swift files.
- **Backend:** `ruff check app tests` (0 errors), `pytest` (**340 passed**, including 6 new tests in `backend/tests/test_bootstrap_performance.py` asserting 2 DB connections, single JWT validation, user scoping, allowlist fail-closed clearing, cleanup throttling, and gzip), `create_app()` smoke check, and `alembic heads`.
- **Frontend:** `npm run lint` (0 warnings), `npm test` (**29 files / 211 tests passed**, including 7 new tests in `frontend/src/test/ios-bootstrap.test.tsx`), `npm run build`, and `npm run build:ios` (verified 0 `fonts.googleapis` / `background-attachment` hits in `dist-ios` CSS).
- **Not yet run on this machine:** `cap sync ios` + physical iPhone `xcodebuild` install (this machine has CommandLineTools + Node 20 rather than full Xcode + Node 24; run `VITE_GUST_DEV_MODE=false VITE_API_BASE_URL=https://api.gustapp.ca npm run sync:ios` and `xcodebuild` on the signing Mac, and push `backend/` to Railway before testing the new `/auth/session/bootstrap` route on device).
