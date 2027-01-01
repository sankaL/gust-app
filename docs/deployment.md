# Gust — Production Deployment Guide

Last updated: 2027-01-01

## Production Topology

Gust runs as a private iPhone-only Capacitor/Swift app (`ca.gustapp.ios`) backed by Railway and Supabase Postgres:

| Component | Host | Domain / Schedule | Notes |
|---|---|---|---|
| Marketing Site (Static HTML/CSS) | **Cloudflare Pages** (`gust-frontend`) | `https://gustapp.ca`, `https://www.gustapp.ca` | Standalone static showcase page from `/marketing` with "Request access" CTA only (no login, no backend connection, `/* /index.html 200`). |
| iOS App (Capacitor 9 + Swift) | Installed directly via Xcode (`DEVELOPMENT_TEAM=9ZM85TW35D`) | Connects to `https://api.gustapp.ca` | Native Keychain session transport (`GustTransport`), segmented on-device recording (`GustRecorder`), background uploads (`GustBackgroundUpload`), and Apple Push (APNs). |
| Backend API (FastAPI) | **Railway** (`gust-prod` / `backend`) | `https://api.gustapp.ca` | Connected to `sankaL/gust-app` (`/backend`, `backend/railway.json`). Runs with `sleepApplication=true` and `DB_NULL_POOL=true`. Also hosts Muse MCP at `https://api.gustapp.ca/mcp`. |
| Combined Scheduled Worker | **Railway** (`gust-prod` / `task-reminder-cron`) | `*/5 * * * *` UTC | Connected to `sankaL/gust-app` (`/backend`, `backend/railway.task-reminder-cron.json`). Runs `/app/.venv/bin/python -m app.ops.run_reminders --mode scheduled` directly against Postgres with `COMBINED_WORKER_ENABLED=true` (handles APNs task alerts, Eastern-time daily/weekly email & APNs digests, retry payload expiry, and daily 4 AM ET retention cleanup without waking `backend`). |
| DB Keepalive Cron | **Railway** (`gust-prod` / `db-keepalive`) | `17 */6 * * *` UTC | `deploy/db-keepalive` pings Supabase Postgres directly via `psql`. |

Retired services (removed 2026-12-18):
- Railway `frontend`, `digest-daily-cron`, and `digest-weekly-cron`
- Pushover notifications, `/internal/reminders` HTTP trigger, desktop web workspace, web login/app routes, and PWA service worker

---

## 0. Deploying the Static Marketing Page (Cloudflare Pages)

```bash
CLOUDFLARE_ACCOUNT_ID="4c9ede46412a1d5b68301dfc9665b9d5" \
CLOUDFLARE_API_TOKEN="<cf-pages-token>" \
npx wrangler pages deploy marketing --project-name=gust-frontend --branch=main
```

---

## 1. Building & Installing the iOS App

Requires Node 24 (`@capacitor/cli@9.2.0` requires Node `>=24.0.0`) and Xcode signed with Team `9ZM85TW35D`. If Xcode is not the selected developer directory, set `DEVELOPER_DIR` to its `Contents/Developer` folder first:

```bash
cd frontend
VITE_GUST_DEV_MODE=false VITE_API_BASE_URL=https://api.gustapp.ca npm run sync:ios

xcodebuild -project ios/App/App.xcodeproj \
  -scheme App \
  -configuration Debug \
  -destination 'id=<IPHONE_UDID>' \
  -derivedDataPath /tmp/gust-ios-derived \
  DEVELOPMENT_TEAM=9ZM85TW35D \
  -allowProvisioningUpdates \
  build

xcrun devicectl device install app --device <IPHONE_UDID> \
  /tmp/gust-ios-derived/Build/Products/Debug-iphoneos/App.app
```

---

## 2. Deploying Backend & Scheduled Worker Changes (Railway)

### Automatic Deploy
- Pushing to `main` triggers Railway's GitHub auto-deploy for `backend` (runs `alembic upgrade head` in `preDeployCommand`, then starts Uvicorn). `task-reminder-cron` did not redeploy on the 2027-01-01 push, so deploy it manually after every backend release.
- CI (`.github/workflows/ci.yml`) validates frontend lint/test/build and backend ruff/pytest/alembic heads on every push and PR.

### Manual Deploy (Railway CLI)
```bash
# Deploy backend + combined scheduled worker
bash scripts/prod/deploy-railway-prod.sh

# Or deploy a single service
bash scripts/prod/deploy-railway-prod.sh backend
bash scripts/prod/deploy-railway-prod.sh task-reminder-cron
```

### Verify Backend & Combined Worker
```bash
# 1. Verify API health (wakes backend cleanly if sleeping)
curl -fsS https://api.gustapp.ca/health

# 2. Verify recent 5-min combined worker runs exited cleanly
railway deployment list --service task-reminder-cron --environment production --limit 5
```

---

## 3. Cost & App Sleeping Guardrails

- **Keep `DB_NULL_POOL=true` on Railway `backend` and `task-reminder-cron`:** Without `NullPool`, SQLAlchemy holds idle Postgres connections open with `keepalives_idle=60`, which resets Railway's 10-minute idle timer and prevents `backend` from sleeping.
- **Keep `task-reminder-cron` calling Postgres directly:** The combined worker executes `app.ops.run_reminders --mode scheduled` against Postgres directly so 5-minute ticks never wake the `backend` API service.
