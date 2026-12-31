# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

Deploy Window Manager — a tool for banking marketplace teams to know which days/hours are safe to deploy, based on a promotional calendar. Deploys are blocked or restricted when active promotions are running (a deploy interrupts push communications and purchase flows).

## Stack

- **Backend**: FastAPI + SQLAlchemy 2 + PostgreSQL + Alembic + Pydantic v2
- **Frontend**: Next.js 14 (App Router) + TypeScript + Tailwind CSS
- **Auth**: JWT (python-jose), bcrypt (passlib + bcrypt==3.2.2 pinned for compatibility)
- **Infra**: Docker + docker-compose

## Common commands

### Backend

```bash
cd backend

# Run locally (requires a running Postgres). Settings come from backend/.env
# (core/config.py); the default DATABASE_URL points at host `db` (Docker),
# so set DATABASE_URL=postgresql://deploy_user:deploy_pass@localhost:5432/deploy_db
uvicorn app.main:app --reload

# Run all tests
pytest

# Run a single test file
pytest tests/test_engine.py -v

# Run a specific test
pytest tests/test_engine.py::test_promo_especial_no_rule_returns_bloqueado -v

# Seed the database
python -m app.db.seed

# Create a new Alembic migration
alembic revision --autogenerate -m "describe change"

# Apply migrations
alembic upgrade head
```

### Frontend

```bash
cd frontend

npm install
npm run dev      # http://localhost:3000
npm run build    # also the only type check — there is no lint/tsc script
npm run start
```

There is no linter or formatter configured for either backend or frontend. Backend tests cover only pure functions with no DB or network: the rules engine (`test_engine.py`), CMO metrics (`test_executive.py`), GA4 bot heuristics (`test_bot_detection.py`), GA4 access merging (`test_ga4_access.py`) Cloudflare IP/UA classification (`test_cloudflare_classify.py`) Cloudflare live analytics summaries (`test_cloudflare_analytics.py`), security anomalies/posture/exposure (`test_security_anomalies.py`, `test_security_posture.py`, `test_security_exposure.py`, `test_security_report.py`, `test_security_geo.py`, `test_security_firewall.py`), the panic button (`test_panic.py`), the IP verdicts (`test_security_ips.py`), security redirects (`test_security_redirects.py`), integrator traffic (`test_integrators.py`) the integrator monthly report (`test_integrator_monthly.py`) and API keys (`test_api_keys.py`). Keep new logic in these modules I/O-free so it stays testable the same way.

### Docker (full stack)

```bash
# From repo root — starts Postgres + backend (with seed) + frontend
docker-compose up --build

# Tear down and remove volumes
docker-compose down -v
```

Production uses `docker-compose.prod.yml` (env-var-driven secrets/ports, no host Postgres port, `restart: unless-stopped`). Backend/frontend ports are bound to `BIND_ADDR` (default `127.0.0.1`) so the app is not reachable by server IP; public traffic comes Cloudflare Tunnel → Nginx Proxy Manager → `http://deploy-frontend:3000` over the external Docker network `PROXY_NETWORK` (default `proxy-net`), which must exist on the host. Because the frontend also sits on that shared network, it reaches the backend through the unique alias `deploy-wm-backend` (`BACKEND_URL=http://deploy-wm-backend:8000`), never the bare service name `backend`: other stacks on `proxy-net` have a `backend` too and Docker DNS would resolve to theirs. `redeploy-prod.sh [--no-cache]` pulls latest git, rebuilds backend+frontend images, and force-recreates them — needed because the prod host (Portainer) only re-applies `command:` on redeploy, not image rebuilds.

## Architecture

### API routing (frontend → backend)

All API calls go through a catch-all Next.js App Router handler at `frontend/app/api/[...path]/route.ts`. It proxies every method to the backend, manually following FastAPI's trailing-slash 307 redirects (undici can't resend a streamed body on redirect). The `BACKEND_URL` env var controls the target (`http://backend:8000` in Docker, `http://localhost:8000` locally).

### Rules engine (`backend/app/rules/engine.py`)

This is the core. The engine is **stateless** — it receives lists of `Promotion` and `DeployRule` ORM objects and returns computed `DeployWindowDay` values. No DB calls inside the engine.

Key invariants:
- `BLOQUEADO > RESTRINGIDO > LIBRE` — the most restrictive status always wins when multiple promotions are active on the same day.
- Default fallback (no matching rule): `PROMO_ESPECIAL` → `BLOQUEADO`, `PROMO_NORMAL` → `RESTRINGIDO`.
- Rules match on `promo_type` AND `promotion.criticality >= rule.min_criticality`. When multiple rules match, the most restrictive one wins.
- Restricted windows are **intersected** (not unioned) across promos — the tightest common window is used.
- `can_deploy_now` uses `pytz` to evaluate current local time against the window in the country's timezone.

### Deploy status flow

```
GET /deploy-windows        → loads Promotions + DeployRules from DB → engine.compute_windows() → DeployWindowDay[]
GET /deploy-status/today   → same, but single day + adds can_deploy_now boolean
GET /public/status         → all clients, any logged-in role; merges GA4 realtime + in-memory tracker for active users
GET /public/calendar       → all clients, any logged-in role; month grid of merged deploy status, used by /landing
```

`GET /public/status` is the heaviest endpoint: per client it fans out GA4 and Cloudflare fetches in parallel thread pools, then attaches `cloudflare` (via `cloudflare_service.public_summary`) and `bot_suspicion` (via `bot_detection.assess_bot_suspicion`) to each client. Both the landing grid and `/landing/[slug]` read only this one endpoint.

**Traffic-threshold override**: `Client.user_threshold` (nullable int) lets a client force `BLOQUEADO` when live traffic spikes, independent of any promotion. In `GET /public/status`, if `user_threshold` is set and current active users (GA4 realtime if configured, else the in-memory tracker) reach or exceed it, the engine's computed status is overridden to `BLOQUEADO` and `can_deploy_now` is forced `False`. This override is UI-facing only (`/landing`, `/public/status`) — it does not touch `compute_windows()`/`compute_day_status()` in the rules engine itself, and is not applied by the authenticated `/deploy-windows` or `/deploy-status/today` endpoints.

### Scheduler (APScheduler)

`backend/app/scheduler.py` runs a `BackgroundScheduler` (UTC) that sends Google Chat webhook notifications at up to 3 configurable daily times. Jobs are rebuilt whenever `NotificationConfig` is updated via `POST /notifications/config` and are restored from DB on startup (`lifespan` in `main.py`).

### GA4 integration

GA4 service account credentials are stored as JSON in the `integration_configs` table under key `ga4_service_account`. Clients can have a `ga4_property_id`; `GET /ga4/realtime` fetches active users for all configured clients in parallel (up to 8 threads). The public status endpoint uses GA4 data when available, with a fallback to the in-memory GTM tracker (`services/tracker.py`) which counts page view events in a 5-minute sliding window. The tracker is fed by `GET /tracking/{client_id}/ping` — a public, CORS-open endpoint returning a 1x1 GIF so it can be fired as a GTM Custom Image tag. Tracker state is per-process memory (lost on restart, not shared across workers).

**Property access (who can see each GA4 property)**: `GET /ga4/access` and `GET /ga4/access/{client_id}` (admin only) call the GA4 Admin API REST `accessBindings` (v1alpha) through `services/ga4_access.py` using the same stored credentials, but with scopes `analytics.readonly` (needed for `properties.get`/`accounts.get`) + `analytics.manage.users.readonly` (needed for `accessBindings.list`). They return property-level users plus users inherited from the parent account. The effective role is the highest of the two, and data restrictions (no-cost/no-revenue) are listed separately. Requirements: the Admin API must be enabled in the Cloud project, and the SA needs the Administrator role (for OAuth, the refresh token needs that scope). If the account-level read fails, the response still returns the property users plus `account_error`. Results are cached 10 min (`?refresh=true` bypasses it). `merge_access()` is pure and tested in `test_ga4_access.py`. In `/admin` → GA4, each client has a "Ver usuarios" button that opens a modal with CSV export, plus an "Exportar usuarios de todos" button. The CSV uses `;` + BOM so Excel in Spanish opens it correctly.

`IntegrationConfig` doubles as generic key/value storage beyond GA4 creds: `GET /public/status` tracks the day's ecosystem-wide peak concurrent users under key `ecosystem_peak_today` (`{"date": ..., "peak": ...}`), persisted on every new peak so it survives container restarts (`tracker.set_peak_state()` reloads it at startup).

### Executive (CMO) view

`GET /executive/overview` (auth required, because revenue must never reach `/public/*`) builds the whole `/executive` payload. `services/ga4_reports.py` runs two GA4 Data API batches per property (max 5 reports per batch):
- Batch 1: `SERIES_DAYS` (180) days of daily sessions/keyEvents/purchases/revenue, plus 7-day breakdowns by channel, campaign, device and new-vs-returning (with engaged sessions + engagement time).
- Batch 2 (optional, ecommerce detail): the funnel events (`view_item` → `add_to_cart` → `begin_checkout` → `purchase`) and the top 10 items by revenue. If it fails, the property still renders without funnel/items.

It caches the result for 1h and returns stale data on error. The APScheduler job `executive_warm` (every 30 min) keeps that cache warm. All of the math lives in `services/executive.py` and is pure:
- Windows cover complete days only: the last 7 days vs. the 7 before them.
- The conversion metric is purchases when the property reports ecommerce, otherwise key events.
- Revenue is grouped per currency; there is no FX conversion. Average ticket and revenue per session are computed per currency.
- Promo lift is the average per day during the promo vs. up to 14 earlier days with no promos for that same client. `promo_ranking()` aggregates every measurable promo of the last `HISTORY_DAYS` (= `SERIES_DAYS` − baseline lookback) by type.
- `month_to_date()` / `ecosystem_mtd()`: current month up to yesterday vs. the same days of the previous month, plus a linear month-end projection.
- `traffic_quality()` flags channels/campaigns with ≥100 sessions and very low engagement/conversions (`likely`/`possible`). These are a GA4-only heuristic, separate from `bot_detection.py`. The current Cloudflare `bot_share` is shown next to them.
- `funnel_steps()`, `segment_rows()` (device, new vs. returning), `calendar_load()` (blocked/restricted days this month, from the rules engine including repository-linked clients). Traffic-threshold blocks are **not** included because their history isn't stored.
- `alerts()` flags week-over-week drops ≥20% (with minimum-volume guards). `digest_text()` renders the Google Chat weekly digest.

Weekly digest: config lives in `IntegrationConfig` key `executive_digest` (`enabled`, `webhook_url`, `weekday` 0=Mon, `time` HH:MM UTC, `base_url`). The scheduler job `executive_digest` (`rebuild_digest_job()`) is restored in `lifespan` and rebuilt on save. Admin endpoints: `GET/POST /executive/digest/config`, `POST /executive/digest/test`, `GET /executive/digest/preview`. UI: `/admin` → Notificaciones.

`backend/scripts/check_ga4_ecommerce.py` is a read-only check of which properties really report ecommerce.

### Cloudflare integration & bot detection

Credentials (`account_id` + `api_token`) live in `IntegrationConfig` under key `cloudflare` (`get_cf_creds()` in `api/endpoints/cloudflare.py`). A client is linked to Cloudflare through `Client.site_host` (stored normalized by `normalize_host()`: no scheme, path, port or `www.`), which is matched to the account's zone that contains it. `cloudflare_service.get_bot_traffic()` queries the GraphQL Analytics API for the last 15 minutes and returns bot/datacenter IPs only (residential IPs are never returned), plus zone `health` and `firewall` events. Data is cached in process memory (zones 1h, traffic 2 min). Zones on the Free plan lack ASN and firewall data; the service records this in `_no_asn_zones`/`_no_fw_zones` and degrades without failing.

**Live analytics ("Analytics de Cloudflare" in `/executive`)**: `GET /executive/cloudflare` (auth required) calls `cloudflare_service.get_analytics()` per client with a `site_host`, independent of GA4 (covers clients whose GA4 is unavailable, e.g. embedded in another app). It returns the last 15 min (requests, bytes, visits when the plan has them, cache hit ratio by requests/bytes, breakdown by `cacheStatus`, top 25 paths with per-path 4xx/5xx, 5xx, origin latency) plus a 60-min per-minute series (requests and bytes, cached vs. origin). A second, optional query (`_fetch_extras()`, run in parallel) adds `breakdowns` (country, device, browser, OS, content type, referer, host, method, protocol, status code) and `status_series` (2xx–5xx per minute). It never breaks the core numbers: if the batch fails, each dimension is retried alone and the ones the zone's plan rejects are remembered in `_bad_dims`. The math is pure (`summarize_analytics()`, `summarize_breakdowns()`, `ecosystem_analytics()`, which also merges breakdowns and the per-minute series). It is cached 60 s, and stale data is returned on error. The frontend (`components/executive/cloudflare.tsx`) polls every minute and includes it in the CSV. `/landing/[slug]` (not the main `/landing`, where it was too much) shows the same section from `GET /public/cloudflare` (`build_cloudflare_live(db, public=True)`): `public_analytics()` keeps paths but masks id-like segments (numbers, UUIDs, hashes, tokens → `:id`, see `mask_path()`) and merges the results, and raw error text is dropped. With `publicView`, the component hides setup hints and renders nothing when there is no data.

**Endpoint security** (`services/endpoint_security.py`, admin-only routes `/cloudflare/watched` and `/cloudflare/endpoint-security`, UI in `components/admin/EndpointSecurity.tsx` inside the admin Cloudflare tab): per-endpoint attack metrics for a host + path prefix (e.g. `/payments/intentions/:publicId`) — every IP that hit it (up to `MAX_IPS`, searchable + CSV) with per-IP rate, user agents, distinct `publicId`s (enumeration) and 4xx share, plus a user-agent breakdown, firewall events and a suggested WAF expression. Unlike the bot view it returns **all** IPs including residential, so it must stay admin-only and never reach `/public/*`. Watched URLs persist in `IntegrationConfig` key `cloudflare_watched_endpoints`. `parse_endpoint`/`analyze`/`analyze_firewall` are pure and tested in `test_endpoint_security.py`.

**Security section** (`/security`, admin only; router `api/endpoints/security.py`, UI `app/security/page.tsx`): anomaly detection on the same watched URLs (`cloudflare_watched_endpoints`, which now also carry `kind` = login|payments|api|public, tuning thresholds, and optional per-URL `countries`). The plan is Free (no ASN/firewall, short retention), so the scheduler job `security_checks` (`run_checks()`, every 10 min) stores each endpoint's traffic per UTC hour in `security_endpoint_hours` (migration `017_add_security`; only missing hours are fetched, kept 35 days) as the baseline, analyses the last 15 min with `endpoint_security.get_endpoint_security()`, and queries every watched host for scanner probes (`scanner_patterns()`: `SCANNER_PATTERNS` (.env, .git, wp-login…) plus any `.php` unless `security_config.uses_php`). `scanner_findings()` groups the hits into `SCAN_FAMILIES` (WordPress, Vulnerabilidades de PHP, secrets, backups, Java, corporate VPN/mail, IoT, RCE), tags known exploit paths with `SCAN_HINTS` (CVE names) and returns a copyable Block expression (`block_expression()`, Free-plan custom rule; it keeps `/.well-known/`). The pure detectors in `services/security_anomalies.py` (tested in `test_security_anomalies.py`) flag Tor (`T1`), countries outside the expected list (default AR, CO, PA, US in IntegrationConfig `security_config`), volume vs. the same hour of day, ID enumeration, per-IP bursts, scripted clients, 4xx (credential stuffing on login) and 5xx. Anomalies become `security_incidents`, deduplicated by endpoint + kind (`merge_decision()`: a repeat within 2 h updates, a higher severity escalates; 6 h unseen auto-resolves) and new/escalated ones go to the Google Chat webhook of `security_config` when ≥ `min_severity`. "Postura" (`services/security_posture.py`, `evaluate()` pure, tested in `test_security_posture.py`) reads each zone's settings, Bot Fight Mode and the rate-limit/custom-rule entrypoints over REST (token needs Zone Settings:Read, Zone WAF:Read, Bot Management:Read; what it can't read shows as "unknown" and isn't scored) and suggests copyable WAF expressions (geo Managed Challenge + rate limit). Like endpoint security, it lists residential IPs: never expose it under `/public/*`.

Phase 2 additions:
- **Backfill**: the first check of each endpoint per process (`backfill()`, `_backfilled`) pulls up to `BACKFILL_HOURS` (7 days) of missing hours, one day per query, newest first. It stops at the first day the plan refuses.
- **More detectors**: hourly rows also store `uas` (User-Agent families via `ua_family()`, versions → `#`).
  - `detect_new_uas()` flags never-seen clients with real volume, once there are ≥ `NEW_UA_MIN_HOURS` of UA history.
  - `detect_spoofing()` flags an active integrator's UA pattern used from an IP that isn't one of its own. If the integrator registered no IPs, it only flags Tor or an unexpected country.
- **Allowlist / mute**: table `security_allow_rules` (migration `018`); `type` is ip, ua (contains, case-sensitive) or kind. A rule can be per `endpoint_key` and can have `expires_at`.
  - `apply_allow_to_live()` removes allowed traffic before the detectors run.
  - `apply_allow_to_anomalies()` drops muted kinds and allowed IPs from the evidence.
  - Routes: `GET/POST/DELETE /security/allow`.
- **Repeat offenders**: `repeat_offenders()` takes IPs from incident evidence that show up in ≥2 incidents or on ≥2 endpoints, served by `GET /security/offenders?days=`.
- **Weekly digest**: the `security_config` fields `digest_enabled`, `digest_weekday` and `digest_time` (UTC) drive the scheduler job `security_digest` (`rebuild_security_digest_job()`, restored in `lifespan`, rebuilt on save). The text comes from `digest_text()`. Routes: `GET /security/digest/preview` and `POST /security/digest/test`.
- **Already stopped by Cloudflare**: `endpoint_security.fetch_mitigation()` asks, for the same filter, what Cloudflare did with each request. It uses `securityAction` when the plan exposes it. Otherwise it falls back to 403/429 at the edge with no `originResponseStatus`. A mode the plan refuses is remembered per zone in `_mit_unsupported`; transient errors are not. If neither mode works, `mitigation` is None and nothing changes.
  - `summarize_mitigation()` (pure) gives the totals by IP and country plus `mitigated_4xx`. `attach_mitigation()` puts `mitigated` on each `top_ips` row.
  - `security_anomalies.mark_mitigated()` measures, per anomaly, the share of its own traffic that was stopped: its IPs, its countries (geo/tor), the script IPs (automation), the new UA families, or the excess over the usual volume. At ≥ `MITIGATED_SHARE` (90%) the anomaly gets `mitigated`, drops to `low` (the original severity stays in `evidence.original_severity`), sorts last and is never sent to Chat. The incident is lowered on update too, so if Cloudflare stops blocking it escalates and notifies again. At ≥ 20% the detail just says how much was stopped.
  - When an incident that was already alerted becomes stopped, `_record()` sends one short `stopped_text()` message ("ahora frenado por Cloudflare"). To avoid flapping around 90%, `keep_mitigated()` keeps a stopped incident stopped until the share falls below `MITIGATED_KEEP` (70%).
  - `detect_errors()` subtracts `mitigated_4xx`, because Cloudflare's own 403/429 aren't failed logins. Scanner findings get the same treatment.
  - Overview `open_incidents` excludes stopped incidents (`shielded_incidents`). The daily report lists them as "Ya frenados por Cloudflare" and the weekly digest counts them.
- **Blocked countries ("Países bloqueados" tab)**: on every check, `sync_blocked()` stores per watched host and UTC hour what Cloudflare stopped on the whole host (edge 403/429 kept by `is_mitigated()`, same action/origin modes and `_mit_unsupported` as mitigation) as `SecurityEndpointHour` rows with key `blocked|<host>`: countries, actions, UA family × country (top `UA_KEEP`) and distinct IPs per country (counts only, no IPs stored). It backfills up to 7 days once per process. `GET /security/geo?days=1|7|30` returns, from the pure `services/security_geo.py` (tested in `test_security_geo.py`), the ranking vs. the previous period (`ranking()`), `new_countries()` (none in the 7 days before, needs ≥3 days of history), `risers()` (≥3× its usual day) and `hops()`: country hopping, i.e. a UA family whose dominant country (≥60% of its blocked requests that hour) changes run after run, ≤3 h apart, across ≥3 countries. Countries blocked at once (a geo rule) have no dominant one, so they never count as a hop.
- **Firewall / WAF log ("Firewall / WAF" tab)**: router `api/endpoints/security_firewall.py` (prefix `/security/firewall`, admin only: it lists residential IPs). The scheduler job `firewall_sync` (`sync_job()`, every 10 min) walks every zone of the watched hosts (zone-wide) from a per-zone cursor in IntegrationConfig `security_fw_state`, and stores rows in `security_firewall_events` (migration `019`, unique `fingerprint`, upsert on conflict, kept 35 days).
  - Mode `firewall`: `firewallEventsAdaptive`, one row per event (Ray ID, rule, action, source), pages of 10,000 ordered by time (`next_cursor()`). Without ASN on the plan it retries without those fields (`no_asn`). On the first run it reaches back 7 d → 3 d → 24 h → 3 h until the plan's retention accepts it.
  - When the plan refuses firewall events (`fw_refused`): edge 403/429 from `httpRequestsAdaptiveGroups` per 5 min, filtered by `is_mitigated()` in the same `action`/`origin` modes as mitigation (no rule name; `count` = requests in that bucket).
  - `GET /security/firewall?days=&host=`: SQL group-bys fed to the pure `security_firewall.summarize()` (tested in `test_security_firewall.py`): totals, series, by action/source/rule/country/ASN/host, top paths and UAs, and per IP days/hours active, first/last seen, `recurrent` (≥2 days, or ≥3 hours spanning ≥6 h) `persistent` (recurrent + seen in the last 24 h) and `top_recurrent` (the 10% of recurrent IPs with the most distinct hours, then days, then events; at least one; `block_top` is their own rule). It flags integrator IPs that got stopped, and `block_expression()` gives a copyable `ip.src in {…}` rule (≤4000 chars) for the recurrent IPs that aren't integrators or allowlisted.
  - `GET /security/firewall/events` is the filterable log (ip, action, source, host, rule, country, free text, only stopped; paginated). `POST /security/firewall/sync` runs a sync now.
- **Daily report ("Resumen diario")**: detailed Google Chat report every `report_every` minutes (15–720) from `report_start` to `report_end` (local time in `report_tz`, default Buenos Aires) on `report_days`. These are `security_config` fields, and `report_webhook` is optional (empty = the alerts webhook).
  - The 1-minute scheduler job `security_report` (`report_job()`) asks the pure `security_report.due_slot()` whether a slot has come up. A slot missed by more than 10 min is skipped. The last sent slot is stored in IntegrationConfig `security_report_state`, marked before sending so a failing send never repeats.
  - `period_start()` makes the first slot of the day cover everything since the previous enabled day's last slot.
  - `build_report()` gathers: incidents (new, still open, resolved in the period); per watched URL, the last 15 min from the in-memory `_state` plus `day_so_far()` (today's stored hours vs. the same span of the previous 7 days); scanner families/CVEs; the Exposición state; and today's repeat offenders. The text is rendered by `report_text()`.
  - Routes: `GET /security/report/preview`, `POST /security/report/test`. Pure logic in `services/security_report.py`, tested in `test_security_report.py` (needs `pytz`).
- **Apply rules**: `POST /security/posture/apply {zone_id, kind: geo|ratelimit, threshold}` (`security_posture.apply_rule()`). It only creates or PATCHes the rule whose description is `RULE_DESC[kind]` ("[Deploy WM] …") in the zone's entrypoint, and never replaces other rules. The token needs Zone WAF: Edit.
  - The geo rule (Managed Challenge) skips kind `api` endpoints, `cf.client.bot` and every registered integrator IP.
  - The rate limit is path-only (Free plan), 10 s period and 10 s timeout.
  - `_rule_state()` reports `applied`/`outdated` per suggestion.

**IPs** (`/security` → IPs; router `api/endpoints/security_ips.py`, prefix `/security/ips`, admin only: it lists residential IPs, never under `/public/*`; pure logic in `services/security_ips.py`, tested in `test_security_ips.py`). The scheduler job `ip_sync` (`sync_job()`, every 10 min, only when `security_config.enabled`) asks Cloudflare, per distinct watched host, for the current and previous UTC hour grouped by IP (requests, status codes, paths, UAs, per-minute peak, scanner-pattern hits, and what Cloudflare stopped in the same `action`/`origin` modes as mitigation). `collect()` merges that per (hour, IP), `assess()` scores it and `keep()` stores the top `KEEP_TOP` IPs per hour plus every IP with a signal in `security_ip_hours` (migration `020`, unique ip+host+hour, upsert, kept 35 days).
- The verdict is an own, explainable score (no LLM, nothing leaves the server): each signal adds points and a Spanish label. Scanner paths (+5 at ≥3 distinct, else +3), known exploit (+2), ≥50% 4xx on a login/payments endpoint (+4, credentials/carding), otherwise ≥60% 4xx (+2), ID enumeration (+3), burst over `BURST_RPM[kind]` (+3), ≥3000 req/h (+2), script UA (+2), Tor (+3), unexpected country (+1), integrator UA from an unregistered IP (−2). Score ≥`ATTACK_SCORE` (6) = `ataque` (high at ≥8), ≥3 = `sospechoso`. Integrator IPs, allowlisted IPs/UAs and our own `probe_ua()` are always `conocido`. ≥90% stopped by Cloudflare sets `stopped`.
- `GET /security/ips?hours=1|6|24|72|168&host=&verdict=&q=&view=ip|hour` returns counts per verdict, `rollup()` per IP (worst verdict, hosts, hours) or raw hourly rows, and `block` (`fw.block_expression()` of the attackers Cloudflare isn't stopping). `POST /security/ips/sync` runs it now (202).
- New `ataque` + high IPs that aren't stopped go to the `security_config` Chat webhook (`to_notify()`, once per IP per 24 h, max 15 per message; sent IPs in IntegrationConfig `security_ip_notified`, pruned after 7 days).

**Antipánico** (`/security` → 🚨 Antipánico; router `api/endpoints/panic.py`, prefix `/panic`, admin only; pure logic in `services/panic.py`, tested in `test_panic.py`, UI `components/security/Panic.tsx`). In case of a hack it sends a client's whole store to a maintenance page and can undo it:
- Activating creates, in each Cloudflare zone of the client's `monitored_hosts()` (store + API hosts, with and without `www.`), one Single Redirect 302 rule in the `http_request_dynamic_redirect` entrypoint, placed first, to the static maintenance page with `?c=<client name>[&m=<message>]` (`target_url()`). Only `/.well-known/` is spared. Our rules are found by the description prefix `[Deploy WM] Antipánico #<client_id> `, so undo works even without stored state, and no other rule is touched. The token needs Zone → Single Redirect → Edit, and hosts must be proxied.
- `POST /panic/{id}/activate {confirm, reason, message}` needs the client name typed exactly (`validate_confirm()`). A partial apply is allowed; it returns 400 (never 5xx: Cloudflare would swap it for its own error page and hide the reason) only when no zone could be applied, and logs that attempt as `activate_failed`. `POST /panic/{id}/deactivate {reason}` removes ours from the stored zones and the current zones. Both log and notify the `security_config` Chat webhook.
- `GET /panic?live=true` reads each zone's live rule state (`rule_state()`: active/outdated/disabled/missing). `check_target()` refuses a page URL that isn't https or is on one of the cut hosts (loop). While active, the stored `target` is the one compared, since it may carry that activation's message. The `/security` banner polls with `live=false`.
- IntegrationConfig keys: `panic_state` (per client: active, who/when, reason, message, target, zones with rule ids), `panic_log` and `panic_config` (`page_url`, default `message`; the Chat "volver atrás" link uses `security_config.base_url`).
- The maintenance page is **not** served by this app: it is the static `cloudflare/maintenance/` (`index.html` + `_headers`), uploaded by hand to Cloudflare Pages, so it keeps working if the deploy app is down and attack traffic never reaches us. It reads `c`/`m` client-side as plain text. `_headers` pins its inline script by SHA-256 in the CSP: recompute it if you edit the script.

**Redirects** (`/security` → ↪️ Redirects; router `api/endpoints/security_redirects.py`, prefix `/security/redirects`, admin only; pure logic in `services/security_redirects.py`, tested in `test_security_redirects.py`, UI `components/security/Redirects.tsx`). Old URLs that still get hit (e.g. `/payments/v1`) are sent somewhere harmless before reaching the origin: one Cloudflare Single Redirect per entry in the same `http_request_dynamic_redirect` entrypoint as the panic button (same token permission, reuses `panic.py`'s `_entrypoint`/`_cf_error`), **appended** after the zone's rules so the panic rule stays first. Rules are recognised by the description prefix `[Deploy WM] Redirect #<id> `; no other rule is touched.
- An entry is a source URL (`parse_source()`: host normalized, `www.` variant included, path without query; `/`, `/.well-known` and wildcards that would cover it refused). `*` is a wildcard anywhere (any characters, like Cloudflare's `wildcard`): `*/payments/v1` (or just `/payments/v1`) = any host, so the rule goes into **every zone** of the account (`zone_hint()` None); `*.tienda.com/…` = the zone of tienda.com; `tienda.com/*/v1`. An entry stores `zones` (one `{zone_id, zone, rule_id, syntax}` per zone; partial applies keep the zones that worked and report the rest in `error`), and the list shows the worst per-zone state. URLs with `*` have no `starts_with` fallback, `match` = prefix (the path and everything under it) or exact, `target` (`check_target()` refuses loops back into the rule), status 301/302/307/308, optional query passthrough, note, `enabled`. The expression uses the case-insensitive `wildcard` operator; if the zone refuses it, it is retried with `eq`/`starts_with()` (`syntax` is stored).
- Creating applies it at once (a Cloudflare failure keeps nothing). Pausing removes the rule and keeps the entry. Changing the host removes the rule from the old zone first. `GET /security/redirects` reads each zone's live state (`rule_state()`: active/outdated/disabled/missing) and the rule's position. Traffic: the scheduler job `redirect_sync` (`sync()`, every 10 min; on create it runs at once and reaches back 24 h → 6 h → 1 h) asks Cloudflare per redirect for the current and previous UTC hour (all case spellings of the path, then `path_matches()` keeps exactly what the case-insensitive rule matches) and stores per hour `requests`, `redirected` (edge 30x), `stopped` (other edge answers) and `origin` (reached the server), plus up to `KEEP_IPS` IPs with country, User-Agents and status codes, as `SecurityEndpointHour` rows with key `redirect|<id>` (no extra table; pruned after 35 days, dropped on delete). `GET …/{id}/traffic?days=1|7|30` (pure `summarize()`) feeds the panel's per-hour/per-day chart and IP table (copy, `ip.src in {…}`, CSV); the list shows `last_24h`. `alerts()` sends Chat (security_config webhook, once per redirect and kind every 6 h, state in `security_redirects_alerted`) on a `spike` (≥`SPIKE_MIN` requests in the hour and ≥5× the median hour of the previous 7 days) or on `origin` traffic after the rule was applied. Those IPs reach **IPs** with signal `dead_url` (+3, type "Uso de URL dada de baja"): `ip_sync` passes every redirect source of the host as `ctx["dead"]`, and for hosts that aren't watched `_feed_ips()` writes the verdicts itself.
- Storage in IntegrationConfig: `security_redirects` (entries), `security_redirects_config` (`default_target`; the UI offers "a la nada" = `http://127.0.0.1/` and the panic maintenance page), and `security_redirects_log`. Every change goes to the `security_config` Chat webhook.

**Exposición** (`/security` → Exposición; router `api/endpoints/security_exposure.py`, prefix `/security/exposure`, admin only; pure logic in `services/security_exposure.py`, tested in `test_security_exposure.py`). The scheduler job `exposure_checks` runs every hour. Each run diffs every zone's DNS records against the snapshot in IntegrationConfig `security_dns_snapshot` (log in `security_dns_log`; NS/MX changes are high severity, and an A record losing its proxy counts as a change). It also compares the posture checks with `security_posture_last` and reports any that got worse. A full run every 23 h (or `POST /security/exposure/check`) also does the following:
- TLS certificate expiry of every host (watched hosts plus each client's `monitored_hosts()`): ≤7 days is high, ≤14 is medium.
- New certificates from crt.sh. The first run is only the baseline, and an alert fires only for names not in DNS. Seen ids are kept in `security_ct_seen`.
- GETs to `PROBES` (.env, .git, backups…). A file counts as exposed only when the body matches the file's signature regex, so an SPA's catch-all 200 doesn't count.
- Home security headers (`header_checks()`; CSP and framing are skipped for API hosts).
- SPF/DKIM/DMARC per zone, read from the zone's DNS records.
- Integrator spikes vs. their own complete `IntegratorTrafficDay` history (`integrator_spikes()`).

Findings go through `security._record()` (same dedup and Chat notification). The tab state is in `security_exposure_state`. Probes send `probe_ua()` = `PROBE_UA` plus a random per-install token (`security_probe_token`), and `run_checks()` allowlists exactly that UA so our own probes are never flagged as a scanner. Reading DNS needs the token permission Zone → DNS → Read; without it the zone shows `dns_error` and the e-mail checks are empty.

`services/bot_detection.py` is a pure scoring heuristic over GA4 realtime data (no IP/UA available there): each signal adds weight, total ≥4 → `likely`, ≥2 → `possible`. Cloudflare's non-search bot share is one extra signal. Below `MIN_USERS`/`CF_MIN_REQUESTS` signals are ignored as noise. GA4 users with unknown country (`(not set)`/`ZZ`) don't count as foreign traffic.

GA4 results are also cached per property in `ga4_service` and stale data is returned on any error (needed to stay within quota). Keep that behavior if you touch the service.

### Integrators (third-party API consumers)

`Integrator` (name, notes, active) has many `IntegratorIP` rows (migration `007_add_integrators`) and many `IntegratorUserAgent` rows (migration `009_add_integrator_user_agents`), because many integrators never share their IPs. An IP belongs to one integrator only (unique) and must be a single address: Cloudflare's `clientIP_in` filter can't take CIDR ranges (`normalize_ip()` rejects them). A User-Agent `pattern` is unique per integrator but may be shared by several (migration `010_shared_integrator_uas`); a request matching a shared pattern counts for each of them and is reported as `shared_requests`, with `shared_with` per pattern. It means "the User-Agent contains it", is case-sensitive, has at least 4 chars and no `%`, and `_` matches any single char. This mirrors Cloudflare's `userAgent_like`, and `make_resolver()` reproduces it locally. The Cloudflare filter is `OR: [{clientIP_in}, {userAgent_like: "%p%"}, …]`. Attribution: a registered IP wins, then the longest matching pattern (all its owners). `Integrator.consumes` (migration `011_add_integrator_consumes`, newline-separated path prefixes, backfilled from paths written in `notes` via `paths_from_text()`) restricts what counts: a request only counts if its path starts with one of the integrator's prefixes (empty = any path), so scanner hits from the same IP (`/login_up.php`, …) are dropped; if the IP owner doesn't consume the path, attribution falls through to UA matches. The Cloudflare filter adds `AND [who, OR clientRequestPath_like "prefix%"]` only when every integrator linked to that client has prefixes; the per-integrator check runs locally in `make_resolver()`/`summarize_zone(path_owner=)`, and the `series` alias then also carries `clientRequestPath`. Traffic rows add `user_agents` (requests per pattern), `detected_ips` (unregistered IPs seen through a UA match, candidates to register) and `ua_seen` (full UA strings). Each integrator is linked to the clients (stores) it operates on through `integrator_clients` (many-to-many, migration `008_add_integrator_clients`; payload `client_ids`, response `clients`). CRUD: `GET /integrators/` (any role), `POST`/`PUT`/`DELETE` (admin). `GET /integrators/traffic?minutes=15|60|360|1440[&client_id=]` (auth; `build_integrator_traffic()`) asks Cloudflare (`cloudflare_service.get_integrator_traffic()`, cached 2–5 min, stale on error) only on the `site_host` of linked clients plus their `Client.api_hosts` (migration `012_add_client_api_hosts`, newline-separated, edited as "Hosts de API" in `/admin` → Cloudflare; for an API served from another domain, e.g. `api-bna.avenida.com`; each host is resolved to its own zone and the rows are added together, see `monitored_hosts()`), and per client only for the IPs of the integrators linked to it. An unlinked integrator is never looked up. Every linked client appears even with zero traffic; a linked client without `site_host` gets `error` instead of a fetch. With `client_id`, only the integrators linked to that client are returned, and the per-client card lists all of them (summary table, then a detail panel each). The pure `services/integrators.py` groups them per integrator → site → (method, masked path) with 4xx/5xx, bytes and a per-bucket series (1/5/15-min buckets by window). The 24 h window may exceed what the zone's plan allows; that shows up as a per-site error. Diagnostic `GET /integrators/{id}/callers?client_id=&minutes=` (auth only, never public: it lists end users' IPs) asks Cloudflare (`get_path_callers()`, zone-wide for each zone of the client's monitored hosts, no host filter, cached 2 min) who calls the integrator's `consumes` paths, and `summarize_callers()` (pure) marks which registered integrator each IP/UA is and whether it hit the client's host or another one in the zone (e.g. `api.*`). The UI shows it as a lazy "¿Quién llama a … en este sitio?" panel (`diagnose` prop, not passed by `<PublicIntegrators>`). UI: `/admin` → Integradores (monitor + ABM, `components/integrators.tsx`) and an "Integradores" card inside each client's Cloudflare detail in `/executive` (`SiteDetail` with `clientId`, not rendered with `publicView`). `/landing/[slug]` shows the same per-client monitor, IPs included (the user wants them visible), from `GET /public/integrators?client_id=&minutes=` (`<PublicIntegrators>`); only raw Cloudflare error text is replaced there. The main `/landing` shows none of it.

**Monthly integrator report ("Enviar estadísticas del monitoreo")**: always one integrator at a time, to keep Cloudflare queries small. Cloudflare keeps only a few days of adaptive analytics, so traffic is stored per client × integrator × UTC day in `integrator_traffic_days` (migrations `013`, `014`; `data` = JSON `compact_day()`, `complete`, `error` = Cloudflare refused that day, `sig` = fingerprint of that integrator's IPs/UAs/paths). `api/endpoints/integrator_reports.py` `sync_pair()` asks Cloudflare only for that integrator's IPs/UAs/paths (`cloudflare_service.get_integrator_range()`, which splits a `[start, end)` range in halves down to 1 h when it hits the 10,000-row limit; a GraphQL-level rejection raises `CloudflareQueryError` and is stored as permanent, network errors are retried), but attributes with every active integrator of the client so a registered IP still wins over a UA match. Report requests **never wait for Cloudflare**: `build_monthly()` answers with what is stored, starts a background sync of the missing days (`_bg` pool, 2 pairs at a time, deduplicated in `_inflight`) and returns `syncing`/`pending_days`; the modal polls every 3 s, and sending is refused (409) while syncing. The hourly scheduler job `integrator_days` (`sync_job()`) keeps every linked pair's month filled. Days fetched: missing, measured before they ended, with a changed `sig`, and today every 10 min (`days_to_fetch()`). The pure math and the e-mail rendering are in `services/integrator_monthly.py`. Averages divide by the measured days, with today counted by its elapsed fraction. Endpoints:
- `GET /integrators/{id}/monthly` and `POST …/send` (auth): one integrator, summed across its clients, with a per-client row.
- `GET /public/integrators/monthly?client_id=&integrator_id=` and `POST …/send` (any role): one integrator on one client (must be linked).

Both take an optional `month=YYYY-MM`.

**Scheduled sending** (`/admin` → Integradores → "Envío periódico", `components/integratorSchedule.tsx`): config in `IntegrationConfig` key `integrator_report_schedule` (`enabled`, `days` = `"1"`..`"28"` or `"last"`, default 10/20/last; `time` HH:MM UTC; `integrator_ids`, empty = every active integrator linked to a client; plus `last_run` with sent/errors). The scheduler job `integrator_report` (`rebuild_integrator_report_job()`, CronTrigger `day="10,20,last"`, misfire grace 1 h) is restored in `lifespan` and rebuilt on save. `run_scheduled()` syncs each integrator's month **synchronously** with `sync_pair()` (unlike the report endpoints) and then e-mails one month-to-date report per integrator, without cooldown. Admin endpoints: `GET/POST /integrators/report-schedule`, `POST /integrators/report-schedule/run` (202, runs in a thread; the UI polls `running`). `schedule_days()`/`cron_days()` are pure and tested. Sending uses the Postmark API (`services/mailer.py`, settings `POSTMARK_SERVER_TOKEN`, `POSTMARK_MESSAGE_STREAM` (default `outbound`), `MAIL_FROM`, which must be a sender signature or domain verified in Postmark). Recipients are fixed on the server (`INTEGRATOR_REPORT_TO`, default `integradores@avenida.com`) and sends are throttled in memory (public 10 min per client and month, auth 1 min). UI: `components/integratorMonthly.tsx`, a modal with KPIs, a daily bar chart, status codes, top endpoints, CSV export and the send button. It opens from each `IntegratorPanel`: on one client when the panel is `single` (landing, `/executive` card), across all clients in the admin monitor.

### Auth

**The whole site is behind login.** `frontend/middleware.ts` redirects every page without an `access_token` cookie to `/login?next=…` (only `/login`, `/api/*` and static assets are exempt), and `/login`, `AuthGuard` and the axios 401 handler send the user back to `next`. On the backend every route requires a JWT, including `/public/*` (router-level `get_current_user`; "public" only means "any role", and those payloads must stay safe for every logged-in user: no revenue, no residential IPs). Exceptions: `/auth/login`, `/auth/google[/config]`, and `GET /tracking/{id}/ping` (fired by shoppers' browsers via GTM). `GET /clients/{id}/logo` is loaded by `<img>`, so it accepts the session cookie too (`get_user_from_header_or_cookie`, GET only).


**API keys** (`/admin` → API Keys, `components/admin/ApiKeys.tsx`, admin-only tab): table `api_keys` (migration `015_add_api_keys`) stores only the SHA-256 of `dwm_…` keys plus `prefix`, `role` (reader/comercial/admin/admin_readonly), `expires_at`, `revoked_at`, `last_used_at` (written at most once a minute). `get_current_user` accepts `X-API-Key: dwm_…` or `Authorization: Bearer dwm_…` besides the JWT and returns a transient `User` (`id=0`, never persisted, `api_key_id` set) with the key's role, so every route works with a key the same as with a user of that role. `admin_readonly` acts as admin (admin-only GETs included) but `get_current_user` refuses every method other than GET/HEAD/OPTIONS with 403 (`allows_method()`), so it can't modify or trigger anything (not even report e-mails). Keys can't manage keys: `/api-keys` uses `require_admin_session`. The plain key is returned only by `POST /api-keys/`. External callers use the site's `/api/...` (the Next proxy forwards headers; middleware exempts `/api/`). Pure helpers in `services/api_keys.py`, tested in `test_api_keys.py`.

Three roles: `admin` (CRUD everything), `reader` (GET only), `comercial` (can create/delete promotions). JWT payload carries `sub` (user id) and `role`. Dependency functions in `api/deps.py`: `get_current_user`, `require_admin`, `require_admin_or_comercial`.

**Google SSO**: `POST /auth/google` takes a Google Identity Services ID token, verifies it (`services/google_sso.py`: signature/audience via `google-auth`, then pure `check_claims()` requiring a verified email whose domain is in `GOOGLE_ALLOWED_DOMAINS` *and* matches the Workspace `hd` claim, so personal Gmail can't pass) and returns the same JWT as `/auth/login`. Unknown users are created on first login with `GOOGLE_DEFAULT_ROLE` (reader) and a random password; emails in `GOOGLE_ADMIN_EMAILS` are promoted to admin; other existing roles are kept. Each Google login also stores the `picture` claim in `users.avatar_url` (migration `016_add_user_avatar_url`; https only, via `avatar_from()`), shown by the header avatar. Disabled when `GOOGLE_CLIENT_ID` is empty: `GET /auth/google/config` (public) tells `/login` whether to render the button. The OAuth client (Web) needs the site origin in "Authorized JavaScript origins".

Frontend: JWT stored in a cookie (`access_token`, 1-day expiry) via `js-cookie`. `AuthProvider` (`lib/auth.tsx`) provides `useAuth()` hook throughout the app. `AuthGuard` component wraps each protected page and redirects to `/login` if not authenticated. On 401 response the axios interceptor in `lib/api.ts` clears the cookie and redirects to `/login`.

### Frontend pages

| Route | Description |
|---|---|
| `/dashboard` | Semáforo per-client: "¿puedo deployar ahora?" |
| `/calendar` | Month grid with color-coded days + detail panel; PDF export is client-side (`@react-pdf/renderer`, `utils/exportCalendarPDF.tsx`) |
| `/promotions` | List + create form (create/delete for admin + comercial) |
| `/admin` | Tabbed admin panel: Countries, Clients, Deploy Rules, Notifications (Google Chat), GA4, Cloudflare, Repositories, Teams, Integrators, API Keys |
| `/security` | Admin only: anomalies on watched URLs, incidents, Cloudflare posture, endpoint investigator, config |
| `/executive` | CMO view (any logged-in role): 7-day business KPIs, per-client table, promo lift, upcoming promos. `/executive/[slug]` is the per-client detail |
| `/landing` | Status page (login required like every page), auto-refreshing from `/public/status` |
| `/landing/[slug]` | Per-client public detail page; slug comes from `clientSlug()` in `components/landing/parts.tsx` (accent-stripped kebab name, falling back to the id) |

Navigation: `components/UserMenu.tsx` (avatar → dropdown with name/email/role, every section the role can open incl. `/landing`, and "Salir") is rendered by both `Navbar` and `LandingHeader`; `NAV_LINKS`/`linksFor()` there is the single list of nav links (Navbar uses it too). The avatar falls back to initials when there is no `avatar_url` or the image fails.

Shared landing UI lives in `components/landing/parts.tsx`. Light/dark/auto appearance: `lib/theme.tsx` (`ThemeProvider`, mode saved in `localStorage.theme`) plus `THEME_INIT_SCRIPT` from `lib/theme-script.ts`, inlined in `<head>` by `app/layout.tsx` so the page doesn't flash the wrong theme. Styling uses Tailwind's `dark` class on `<html>`.

### Schema changes / DB init

The container does **not** just run `alembic upgrade head`. It runs `python -m app.db.init_db`, which handles three cases: fresh DB → `create_all` + `alembic stamp head`; legacy DB with no `alembic_version` → `create_all` + `_patch_missing_columns()` (hand-written `ALTER TABLE`s) + stamp; tracked DB → `alembic upgrade head`. `main.py`'s lifespan also calls `Base.metadata.create_all` on every startup.

When adding a column: update the model, add an Alembic migration in `backend/alembic/versions/` (numbered `00N_*.py`), and if legacy (untracked) DBs must keep working, also add it to `_patch_missing_columns()` in `init_db.py`. The docker-compose `command:` additionally pre-patches `clients.logo_*` columns inline.

### Data model relationships

```
Country → Client → Promotion
DeployRule (global, not per-client) × Promotion → DeployWindowDay (computed, never stored)
Repository ←→ Client (many-to-many via client_repositories)
Team → TeamChannel (webhook destinations), TeamNotificationSlot (time + message, up to 3)
Integrator (consumes = path prefixes) → IntegratorIP (single IPs, unique across integrators), IntegratorUserAgent (UA fragments, unique per integrator, shareable)
Integrator ←→ Client (many-to-many via integrator_clients; traffic is only looked up on linked clients)
IntegratorTrafficDay (client × integrator × UTC day) — stored integrator traffic for the monthly report
ApiKey — programmatic access (hash only), acts with its role
SecurityEndpointHour (endpoint key × UTC hour, baseline) · SecurityIncident (endpoint key + kind)
SecurityAllowRule (ip | ua | kind, optional endpoint + expiry) — known traffic / muted anomalies
SecurityFirewallEvent (fingerprint unique) — stored Cloudflare firewall/WAF log, 35 days
SecurityIpHour (ip × host × UTC hour, unique) — per-IP verdict (score, type, signals), 35 days
IntegrationConfig (key/value store) — GA4 service account JSON, Cloudflare creds, ecosystem_peak_today
NotificationConfig (singleton row) — Google Chat webhook + up to 3 daily notification times
```

`DeployRule` rows are global. To change behavior for a specific promo type/criticality, add/edit a `DeployRule` row — no code change needed.

### Team notifications

`Team` has `deploy_days` (int[], 0=Mon…6=Sun), multiple `TeamChannel` rows (webhook + label), and up to 3 `TeamNotificationSlot` rows (time HH:MM UTC + freeform message). The scheduler fires per-slot jobs (`team_{id}_slot_{1|2|3}`) that check `datetime.utcnow().weekday()` against `deploy_days` before sending — no message goes out on non-deploy days. All channels of the team receive the same message. `POST /teams/{id}/test-notify/{slot}` sends immediately regardless of day for testing.

### Repository linking

Clients that share a repository are linked via the `Repository` model (`/admin` → Repositorios tab). When computing deploy windows or today's status for a client, the engine collects promotions from **all clients sharing the same repository** and returns the most restrictive result. This covers `GET /deploy-windows`, `GET /deploy-status/today`, `GET /public/status`, and Google Chat notifications.

Note: README.md describes a `mobile/` (Expo) app that does not exist in this repo — ignore that section.

## Seed credentials

Configured via env vars in `docker-compose.yml` (`ADMIN_EMAIL`, `ADMIN_PASSWORD`, `COMERCIAL_EMAIL`, `COMERCIAL_PASSWORD`). No `reader` user is seeded.

| Email | Password | Role |
|---|---|---|
| admin@deploy.com | admin123 | admin |
| comercial@deploy.com | comercial123 | comercial |

## OpenAPI docs

Available at `http://localhost:8000/docs` when the backend is running.
