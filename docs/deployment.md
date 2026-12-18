# Gust — Production Deployment Guide

Last updated: 2026-12-17

## Production Topology

| Component | Host | Domain / Schedule | Notes |
|---|---|---|---|
| Frontend (Vite React PWA) | **Cloudflare Pages** (`gust-frontend`) | `https://gustapp.ca`, `https://www.gustapp.ca` | Static `dist/` with SPA fallback (`frontend/public/_redirects`). Old Railway `frontend` service is stopped (`active=0`) and kept only as an emergency rollback target. Scheduled for retirement after the signed personal iOS build completes verification. |
| Backend API (FastAPI) | **Railway** (`gust-prod` / `backend`) | `https://api.gustapp.ca` | Connected to `sankaL/gust-app` (`/backend`, `backend/railway.json`). Runs with `sleepApplication=true` and `DB_NULL_POOL=true`. |
| Task Reminder Cron | **Railway** (`gust-prod` / `task-reminder-cron`) | `*/5 * * * *` UTC | Connected to `sankaL/gust-app` (`/backend`, `backend/railway.task-reminder-cron.json`). Executes `/app/.venv/bin/python -m app.ops.run_reminders --mode scheduled` directly against Postgres so it does **not** wake the `backend` web service. Runs task reminders only while `COMBINED_WORKER_ENABLED=false`; takes over APNs, Eastern-time daily/weekly email briefs, and daily retention once `COMBINED_WORKER_ENABLED=true`. |
| Daily Digest Cron | **Railway** (`gust-prod` / `digest-daily-cron`) | Daily UTC | `deploy/digest-daily-cron` curls `POST /internal/reminders/run?mode=daily`. |
| Weekly Digest Cron | **Railway** (`gust-prod` / `digest-weekly-cron`) | Weekly UTC | `deploy/digest-weekly-cron` curls `POST /internal/reminders/run?mode=weekly`. |
| DB Keepalive Cron | **Railway** (`gust-prod` / `db-keepalive`) | `17 */6 * * *` UTC | `deploy/db-keepalive` pings Supabase Postgres directly via `psql`. |

---

## 1. Deploying Frontend Changes (Cloudflare Pages)

Cloudflare Pages hosts the `frontend/dist` build under project **`gust-frontend`**.

### Build & Deploy via Wrangler (CLI)

1. Ensure the production `VITE_*` build variables are exported (values match the `gust-prod` frontend config; never commit secrets):
   - `VITE_API_BASE_URL=https://api.gustapp.ca`
   - `VITE_GUST_DEV_MODE=false`
   - `VITE_ADMIN_EMAIL=<admin email>`
2. Build and upload `dist/`:
   ```bash
   cd frontend
   VITE_API_BASE_URL=https://api.gustapp.ca \
   VITE_GUST_DEV_MODE=false \
   VITE_ADMIN_EMAIL="<admin-email>" \
   npm run build

   CLOUDFLARE_ACCOUNT_ID="4c9ede46412a1d5b68301dfc9665b9d5" \
   CLOUDFLARE_API_TOKEN="<cf-pages-token>" \
   npx wrangler pages deploy dist --project-name=gust-frontend --branch=main
   ```
   *(Optional: to enable automatic deploys on push to `main`, connect `sankaL/gust-app` to the `gust-frontend` project in the Cloudflare Pages dashboard with root directory `frontend`, build command `npm run build`, output directory `dist`, and the three `VITE_*` build variables above.)*

### Verify Frontend
```bash
curl -fsS -o /dev/null -w "gustapp.ca HTTP %{http_code}\n" https://gustapp.ca/
curl -fsS -o /dev/null -w "www.gustapp.ca HTTP %{http_code}\n" https://www.gustapp.ca/
```

---

## 2. Deploying Backend & Cron Changes (Railway)

### Automatic Deploy (GitHub Actions)
- Pushing or merging to `main` triggers `.github/workflows/ci.yml`.
- When CI succeeds on `main`, `.github/workflows/railway-prod-deploy.yml` runs `scripts/prod/deploy-railway-prod.sh`, which deploys:
  1. `backend` (runs `alembic upgrade head` in `preDeployCommand`, then starts Uvicorn)
  2. `task-reminder-cron` (rebuilt from `/backend` using `backend/railway.task-reminder-cron.json`)
  3. `digest-daily-cron`
  4. `digest-weekly-cron`
- It intentionally skips Railway `frontend` by default so the retired Railway frontend container stays stopped (`active=0`).

### Manual Deploy (Railway CLI)
```bash
# Deploy all default Railway services (backend + crons, excluding retired Railway frontend)
bash scripts/prod/deploy-railway-prod.sh

# Or deploy a single service
bash scripts/prod/deploy-railway-prod.sh backend
bash scripts/prod/deploy-railway-prod.sh task-reminder-cron
```

### Verify Backend & Direct-DB Reminder Cron
```bash
# 1. Verify API health (wakes backend cleanly if sleeping)
curl -fsS https://api.gustapp.ca/health

# 2. Verify recent 5-min reminder cron runs exited cleanly (status EXITED)
railway cron list --project beee81ab-cf45-47ce-9289-d8a09a9984c2 \
  --environment production --service task-reminder-cron --limit 5
```

---

## 3. Cost & App Sleeping Guardrails

- **Keep `DB_NULL_POOL=true` on Railway `backend` and `task-reminder-cron`:** Without `NullPool`, SQLAlchemy holds idle Postgres connections open with `keepalives_idle=60`, which resets Railway's 10-minute idle timer and prevents `backend` from sleeping.
- **Keep `task-reminder-cron` calling Postgres directly:** Do not point `task-reminder-cron` back at `POST /internal/reminders/run?mode=task`; a 5-minute HTTP call permanently blocks App Sleeping on `backend`.
- **Keep Railway `frontend` stopped:** Only pass `frontend` explicitly to `deploy-railway-prod.sh` (and flip Cloudflare DNS CNAMEs back to Railway) if performing an emergency rollback off Cloudflare Pages.
