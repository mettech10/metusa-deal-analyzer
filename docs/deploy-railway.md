# Deploy the Flask backend on Railway

This replaces the suspended Render service. `render.yaml` stays in the repo for rollback. Nothing in this document creates a Railway project; the owner does that.

Railway's config-as-code files (`railway.json`, `railway.toml`) are deprecated for **new** services. Existing services keep reading them until 2027-01-01. A project created now does not pick the file up by itself. The JSON in this repo is the spec to copy into each service's settings. If Railway does attach a config file, point each cron service at its own file under `railway/` so it does not inherit the web start command from the root `railway.json`.

Do not set `PORT`. Railway injects it. Gunicorn binds `0.0.0.0:$PORT` via `gunicorn.conf.py` (default workers `WEB_CONCURRENCY=2`, threads `4`, timeout `120` seconds).

## 1. Web service

1. In Railway, create a project from GitHub repo `mettech10/metusa-deal-analyzer`, branch `master` (after this change is on `master`). Until then, deploy the branch that contains `Dockerfile` and `railway.json`.
2. One service, root directory `/` (the repo root).
3. Builder: **Dockerfile** (`Dockerfile`). Railpack alone will not install `wkhtmltopdf` or Playwright's Chromium, which PDF export and the scrapers need. The image is Python 3.11.11 (same line as `.python-version`).
4. Start command: `gunicorn -c gunicorn.conf.py app:app`
5. Healthcheck path: `/health`. Timeout: 300 seconds (the monolith imports slowly on first boot). `/health` and `/api/health` are public, unauthenticated, and do not touch the database. `/api/health` remains for the old Render check.
6. Restart policy: on failure, 10 retries.
7. Networking: generate the `*.up.railway.app` domain first. Add a custom domain in the service networking settings and create the DNS record Railway shows there (it displays the target; do not guess a CNAME).
8. On Hobby or above, pick a European region in the service settings if one is offered. UK users are the audience.

`/health` returns `{"status":"ok"}`.

## 2. Cron services

Add **one Railway service per cron**, same repo and branch, builder **Railpack** (not the Dockerfile). Railpack reads `requirements.txt` and `.python-version`. The cron process only POSTs to the web service and must exit. Restart policy: **never** (a failed run stays failed; the next schedule tries again). Railway skips a run when the previous one is still active, so a long benchmark must finish and exit.

Copy `cronSchedule` and the start command from the JSON file. Schedules are UTC. Railway cron needs at least 5 minutes between runs, which these satisfy. Railway does not promise the run starts on the exact minute.

Set `BACKEND_URL` on every cron service to the web service's public origin, with no trailing slash (the generated domain, or the custom domain once DNS is live).

| Service | Config file | UTC schedule | Start command | Secret header |
| --- | --- | --- | --- | --- |
| Marketplace publish | `railway/cron-marketplace-publish.json` | `0 6 * * *` (06:00 daily) | `python -m scripts.cron.marketplace_publish` | `X-Cron-Secret: $INTERNAL_CRON_SECRET` → `POST /v1/internal/marketplace/publish` |
| Benchmark refresh | `railway/cron-benchmark-monthly.json` | `0 4 1 * *` (04:00 on the 1st) | `python -m scripts.cron.benchmark_update` | `X-Cron-Secret: $BENCHMARK_CRON_SECRET` → `POST /api/benchmarks/update?source=all` |
| Compliance reminders | `railway/cron-compliance-reminders.json` | `0 8 * * *` (08:00 daily) | `python -m scripts.cron.compliance_reminders` | `COMPLIANCE_CRON_SECRET`, or `BENCHMARK_CRON_SECRET` if that is unset → `POST /v1/compliance/reminders/dispatch` |
| Memory upsert | `railway/cron-memory-upsert.json` | `15 6 * * *` (06:15 daily) | `python -m scripts.cron.memory_upsert` | `X-Cron-Secret: $INTERNAL_CRON_SECRET` → `POST /v1/internal/memory/upsert` |

Each script logs a `[cron]` line and exits non-zero on failure. A missing secret exits 1 before any HTTP call.

Details:

- **Benchmark path.** The route is `/api/benchmarks/update`. That is the path in `render.yaml` on this branch. The Railway script uses the same path.
- **Marketplace publish** with no in-process candidate list does not expire live rows (`expirySkipped: true`). The 06:00 call is safe before a listing feed is wired into the process. When `MARKETPLACE_ENABLED` is not `true` the route returns 404 `feature_disabled` and the script exits 0 with a skip log, so the job is not red while legal sign-off is pending.
- **Memory upsert** writes only when `MEMORY_UPSERT_JSON` is a JSON object with a non-empty `items` array. With the secret set and no payload, it logs and exits 0. `MarketplacePublish` already writes `analysis_snapshot` and `gate_result` memory during the 06:00 publish. Leave this service off until something supplies a payload.
- **Feedback** has no internal cron route. `POST /v1/feedback` is a signed-in user call. Do not add a Railway cron for it. The reflection agent that reads `beta_feedback` runs inside the frontend cron below.

### Jobs that stay on Vercel (dealcheck-uk)

Do not delete these from the frontend `vercel.json`. They can move to Railway later, after an equivalent worker exists in this repo or the cron is pointed at Flask.

| Vercel path | UTC schedule | What it does | Move later? |
| --- | --- | --- | --- |
| `/api/cron/agents` | `0 8 * * *` | `runDueAgents`: market-price, planning-monitor, rental-trend, macro-signal, self-reflection (reads feedback), nurture, discovery | Yes. These agents live in dealcheck-uk, not in this Flask app. Moving them means porting the orchestrator, not just a POST. |
| `/api/cron/compliance-reminders` | `0 7 * * *` | Calls Flask `POST /v1/compliance/reminders/dispatch` | Yes. The Railway cron at 08:00 is that call. Dispatch is idempotent, so both can run without double-sending, but turn the Vercel cron off once the Railway run is the one you want. |
| `/api/cron/article4-update` | `0 3 1 * *` | Frontend Article 4 refresh | Yes, if that job is ever a Flask route. It is not one today. |

GitHub Actions `.github/workflows/golden-nightly.yml` (`0 2 * * *`) stays on GitHub. It runs tests, not the product.

## 3. Environment variables

Mark every row in the Secret column as a Railway secret (sealed variable). Copy values from the suspended Render service. Do not commit them.

`SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_URL` are the same project URL. `SUPABASE_SERVICE_KEY` and `SUPABASE_SERVICE_ROLE_KEY` are the same service-role key; set one. `SUPABASE_ANON_KEY` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` are the anon key; set one. The service role is required for marketplace, memory, compliance, and benchmark writes.

### Web service — required for production

| Variable | Secret | Purpose |
| --- | --- | --- |
| `FLASK_ENV` | no | `production` |
| `FLASK_DEBUG` | no | `false` |
| `SECRET_KEY` | yes | Session signing. Without it, admin sessions die on restart and differ per worker. |
| `SUPABASE_URL` | no | Supabase project URL |
| `SUPABASE_SERVICE_KEY` | yes | Service role. Alias: `SUPABASE_SERVICE_ROLE_KEY` |
| `SUPABASE_ANON_KEY` | yes | Anon key used as an auth fallback. Alias: `NEXT_PUBLIC_SUPABASE_ANON_KEY` |
| `NEXT_PUBLIC_SUPABASE_URL` | no | Alias of `SUPABASE_URL` if the service-role URL var is unset |
| `INTERNAL_CRON_SECRET` | yes | `X-Cron-Secret` for `/v1/internal/*`. Unset → 503 |
| `BENCHMARK_CRON_SECRET` | yes | `POST /api/benchmarks/update` |
| `COMPLIANCE_CRON_SECRET` | yes | Reminder dispatch. Falls back to `BENCHMARK_CRON_SECRET` |
| `ANTHROPIC_API_KEY` | yes | Deal analysis and the advisor |
| `CORS_ALLOWED_ORIGINS` | no | Extra browser origins, comma-separated. See below |

### Web service — flags (set these explicitly)

| Variable | Secret | Suggested value |
| --- | --- | --- |
| `ENGINE_V1_ENABLED` | no | `true` |
| `MARKETPLACE_ENABLED` | no | `false` until legal sign-off |
| `MARKETPLACE_DISCLAIMER_STATUS` | no | `pending_legal` |
| `MARKETPLACE_DISCLAIMER_TEXT` | no | empty until the approved copy exists |
| `COMPS_WIDEN_RADIUS` | no | `false` |
| `ADVISOR_ENABLED` | no | `false` until you want `/v1/advisor/*` |
| `LICENSING_CHECKER_V1` | no | `true` |
| `AI_PROVIDER` | no | `anthropic` |
| `AI_MODEL` | no | model id you already use, or leave unset for the code default |

### Web service — optional integrations

Set the ones Render already had. Leave the rest unset; the related feature degrades.

| Variable | Secret | Used for |
| --- | --- | --- |
| `APIFY_API_TOKEN` | yes | Rightmove, OnTheMarket, SpareRoom, Zoopla actors |
| `FIRECRAWL_API_KEY` | yes | URL scrape fallback |
| `PROPERTY_DATA_API_KEY` | yes | PropertyData |
| `LAND_REGISTRY_API_KEY` | yes | Land Registry client |
| `SCRAPINGBEE_API_KEY` | yes | Legacy scraper path |
| `IDEAL_POSTCODES_API_KEY` | yes | Address → postcode |
| `EPC_API_EMAIL` | no | EPC Open Data login |
| `EPC_API_KEY` | yes | EPC Open Data. Also read: `EPC_API_TOKEN`, `EPC_TOKEN`, `EPC_BEARER_TOKEN` |
| `TFL_APP_ID` | no | TfL |
| `TFL_APP_KEY` | yes | TfL |
| `AIRROI_API_KEY` | yes | Short-let market data. Set it in production; do not rely on any in-code fallback |
| `STRIPE_SECRET_KEY` | yes | Checkout and webhooks |
| `STRIPE_WEBHOOK_SECRET` | yes | `POST /webhook/stripe` |
| `STRIPE_PRICE_ID_PAY_PER_DEAL` | no | Pay-per-deal price id |
| `REQUIRE_SUBSCRIPTION` | no | `true` to gate AI analysis |
| `BREVO_API_KEY` | yes | Waitlist and compliance email |
| `BREVO_SENDER_EMAIL` | no | Verified sender |
| `BREVO_REPLY_TO_EMAIL` | no | Reply-To |
| `NOTIFICATION_EMAIL` | no | Benchmark pipeline notices |
| `NEXT_PUBLIC_SITE_URL` | no | Links inside compliance email. Production site is `https://metalyzi.co.uk` |
| `BRIGHTDATA_USERNAME` | yes | Scraping browser |
| `BRIGHTDATA_PASSWORD` | yes | Scraping browser |
| `BRIGHTDATA_API_KEY` | yes | Status checks |
| `BRIGHTDATA_HOST` | no | Default `brd.superproxy.io` |
| `BRIGHTDATA_PORT` | no | Default `9222` |
| `BRIGHTDATA_ZONE` | no | Default `scraping_browser` |
| `BRIGHTDATA_COUNTRY` | no | Default `gb` |
| `REDIS_URL` or `RATELIMIT_STORAGE_URI` | yes if the URL contains a password | Shared rate-limit store. Unset uses in-memory limits per process |
| `ADMIN_USERNAME` | no | Default `admin` |
| `ADMIN_PASSWORD` | yes | Admin UI. Unset disables password login |
| `ADMIN_SESSION_TIMEOUT` | no | Minutes. Default `30` |
| `WEB_CONCURRENCY` | no | Gunicorn workers. Default `2`. Use `1` if the service is close to its memory limit |
| `GUNICORN_THREADS` | no | Default `4` |
| `GUNICORN_TIMEOUT` | no | Seconds. Default `120` |
| `COMPLIANCE_UPLOAD_DIR` | no | Local evidence dir when not using Supabase storage |
| `SCRAPER_CONCURRENCY` | no | SpareRoom scraper. Default `5` |
| `SCRAPER_DELAY_MS` | no | Default `1500` |
| `ADVISOR_MODEL` | no | Overrides `AI_MODEL` for the advisor |
| `ANTHROPIC_MODEL` | no | Older alias of the model id |
| `ADVISOR_MAX_TOKENS` | no | Default `1000` |
| `ADVISOR_REVIEW_MAX_TOKENS` | no | Default `700` |
| `ADVISOR_MEMORY_MAX_TOKENS` | no | Default `300` |
| `ADVISOR_TIMEOUT_SECONDS` | no | Default `60` |
| `ADVISOR_MAX_TOPICS` | no | Default `6` |
| `ADVISOR_MAX_KNOWLEDGE_CHARS` | no | Default `48000` |
| `ADVISOR_MAX_HISTORY` | no | Default `10` |
| `ADVISOR_DAILY_LIMIT_FREE` | no | Default `8` |
| `ADVISOR_DAILY_LIMIT_PAY_PER_DEAL` | no | Default `15` |
| `ADVISOR_DAILY_LIMIT_STARTER` | no | Default `40` |
| `ADVISOR_DAILY_LIMIT_PRO` | no | Default `120` |
| `ADVISOR_DAILY_LIMIT_UNLIMITED` | no | Default `400` |

### Cron services only

| Variable | Secret | Which services |
| --- | --- | --- |
| `BACKEND_URL` | no | All four |
| `INTERNAL_CRON_SECRET` | yes | Marketplace publish, memory upsert. Same value as the web service |
| `BENCHMARK_CRON_SECRET` | yes | Benchmark. Same value as the web service |
| `COMPLIANCE_CRON_SECRET` | yes | Compliance. Same value as the web service |
| `MEMORY_UPSERT_JSON` | yes | Memory upsert only, and only when you have a real `{"items":[...]}` payload |

### Do not set in production

`ADVISOR_FORCE_MEMORY`, `ADVISOR_FORCE_PLAN`, `MARKETPLACE_FORCE_MEMORY`, `MEMORY_FORCE_MEMORY`, `FEEDBACK_FORCE_MEMORY`, `COMPLIANCE_FORCE_MEMORY_STORE`, `MTD_FORCE_MEMORY_STORE`, `MTD_ALLOW_MEMORY_STORE`. Those force in-memory stores.

`JINA_API_KEY` is on the old Render blueprint and is not read by the current Python. `HUBSPOT_API_KEY`, Paddle keys, and `MAIL_*` are frontend or unused here.

### CORS

These origins are allowed in code:

- `https://metalyzi.co.uk`
- `https://www.metalyzi.co.uk`
- `https://dealcheck-uk.vercel.app`
- `https://metusaproperty.co.uk`
- `https://analyzer.metusaproperty.co.uk`

Vercel preview URLs are not covered by that list. Set `CORS_ALLOWED_ORIGINS` to the exact preview origins you use, comma-separated, for example `https://dealcheck-uk-git-some-branch-mettech10.vercel.app`. There is no wildcard.

### Supabase migration for listing photos

Apply `supabase/migrations/20261209_marketplace_deal_images.sql` after the marketplace table from the previous migration exists. It adds `image_url text null` and `image_source text` (`listing`, `streetview`, or `placeholder`). Do that in the Supabase SQL editor. This repo does not run it.

## 4. Point the frontend at Railway

In the Vercel project for `mettech10/dealcheck-uk`, set the backend origin to the Railway URL (no trailing slash). The frontend checks these names and uses the first that is set, otherwise it still falls back to `https://metusa-deal-analyzer.onrender.com`:

- `NEXT_PUBLIC_ANALYZER_API_URL` (the documented key)
- `BACKEND_API_URL`
- `ANALYZER_API_URL`
- `ANALYZER_URL`
- `METUSA_API_URL`
- `NEXT_PUBLIC_BACKEND_API_URL`

Set `NEXT_PUBLIC_ANALYZER_API_URL` and `BACKEND_API_URL` both, so a single leftover Render value cannot win. Redeploy the frontend after changing them.

## 5. Plan

Figures below are what Railway's docs state (pricing and plans pages). This is not a quote for a future invoice.

| Plan | Subscription | Included usage | Fit |
| --- | --- | --- | --- |
| Free | $0 | $5 of usage per month, resets each cycle | Not this deployment. Services sleep after a few idle minutes. No cron jobs, no custom domains. One project, up to 3 services, 0.5 GB RAM each. The web service plus these crons is more than 3 services. |
| Hobby | $5 / month | $5 of resource usage (the subscription counts toward usage) | The plan that matches this app: always-on services, cron, custom domains, region choice, up to 50 services. One owner. |
| Pro | $20 / month | $20 of resource usage | When you need workspace members. Not required for a single owner. |

Resource rates on top of the subscription, billed by the minute for what is actually used: RAM $10 / GB / month, CPU $20 / vCPU / month, egress $0.05 / GB. Builds are free. Cron services are billed while the process is running, not while they wait for the next schedule.

Railway's own equivalence for $5 of usage, if the whole amount went to one resource: about 500 MB of RAM around the clock, or 0.25 vCPU around the clock, or 100 GB of egress. An always-on API larger than that uses more than the included $5, and Hobby then bills the difference. Watch the usage page and set a spend limit. Do not expect the $5 subscription to cover a large Chromium-backed service by itself.

Image size: Free caps images at 4 GB. The Dockerfile installs Chromium and wkhtmltopdf, so use Hobby (100 GB image limit) if the built image is over 4 GB.

## 6. Rollback

`render.yaml` is unchanged in behaviour and marked deprecated. To go back, point the frontend origin at the Render URL again and leave the Railway services stopped. Do not delete `render.yaml` until Railway has been the live backend for a while.
