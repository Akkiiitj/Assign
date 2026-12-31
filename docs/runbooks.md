# Operations, Security & Incident Runbooks

## 1. Setup

```sh
cp .env.example .env
# Replace every CHANGE_ME_... placeholder in .env with strong local secrets
docker compose up -d --build
```

Verify the local endpoints:
- Application & Edge Proxy: <http://127.0.0.1:8080>
- Prometheus Alerts (when running `--profile monitoring`): <http://127.0.0.1:9090/alerts>
- Grafana Dashboard (when running `--profile monitoring`): <http://127.0.0.1:3001>

To start the monitoring profile alongside the application stack:

```sh
docker compose --profile monitoring up -d --build
```

## 2. Rollback

```sh
git checkout <previous-good-tag-or-commit>
docker compose up -d --build api worker edge
docker compose exec -T -e BASE_URL=http://edge:8080 api python - < security/test_rls_idor.py
```

If a frontend bundle regression (`VITE_API_BASE_URL` pointing to loopback) occurred, rebuild `edge` with `VITE_API_BASE_URL=/api` and verify `dist/` has no `localhost` / `127.0.0.1` references or `*.map` files before redeploying.

## 3. Incident Response Steps

### `FrontendApiTrafficDrop` (SEV-1 — Zero 2xx API traffic for 2m)
1. **Triage:** Check <http://127.0.0.1:9090/alerts> and confirm `up{job="api"} == 1` vs. zero `2xx` requests reaching `/api/*`. Inspect the live frontend JS bundle via `python3 security/agent_exposure_audit.py` or `curl -s http://127.0.0.1:8080/assets/...` for `http://localhost:8000` or broken `VITE_API_BASE_URL`.
2. **Contain:** Stop manual deployments immediately; verify Nginx `edge` container health and routing (`docker compose ps`, `docker compose logs --tail=100 edge`).
3. **Preserve Evidence:** Capture `docker compose logs api edge`, Prometheus alert state, and the failing frontend bundle asset hash/commit SHA before overwriting containers.
4. **Remediate:** Roll back to the last known-good commit/image (`git checkout <good-sha> && docker compose up -d --build edge`) or rebuild with `VITE_API_BASE_URL=/api` passing the CI bundle guard.
5. **Recover:** Confirm `2xx` rate recovers in Prometheus/Grafana and run `python3 scripts/reconcile_credits.py --dry-run` (then `--apply` if any `FAILED` jobs lack `RELEASE`/`CAPTURE` rows).
6. **Communicate:** Post status updates to affected users/stakeholders and open a blameless postmortem in `docs/postmortem.md`.

### `AuthFailureSpike` (`eduad_auth_failures_total` > 0.2/s for 1m)
1. **Triage:** Inspect alert label `reason` (`bad_credentials`, `invalid_token`, `missing_token`, `invalid_signed_url`, `non_admin_access`) and JSON logs (`docker compose logs --tail=200 api | grep auth`).
2. **Contain:** Verify Nginx edge rate limiting is active (`429` responses in `edge` logs); block abusive source IPs/ASNs at the production WAF/edge if traffic is distributed or sustained.
3. **Preserve Evidence:** Export `api` and `edge` logs containing `request_id`, `path`, `status`, and failure `reason` timestamps.
4. **Remediate:** If `invalid_signed_url` or `invalid_token` indicates key compromise, rotate `JWT_SECRET` / `SIGNED_URL_SECRET` and force re-authentication; if `non_admin_access` targets `/api/admin/jobs`, audit affected accounts.
5. **Recover:** Confirm `AuthFailureSpike` resolves in Alertmanager/Prometheus and verify legitimate login + RBAC via `security/test_rls_idor.py`.
6. **Communicate:** Notify security/engineering leads; escalate to user notification if credential stuffing succeeded against any account.

### `AbnormalApiRequestVolume` (API traffic > 8 req/s for 1m)
1. **Triage:** Check Grafana **EduAd Studio — Ops & Security Overview** and `edge` access logs to identify top endpoints (`/api/generate`, `/api/jobs`, `/api/auth/login`) and client IPs.
2. **Contain:** Confirm Nginx `limit_req` zones are throttling bursts with HTTP `429` (verify with `python3 security/scrape_test.py` in staging/local); tighten edge/WAF rate rules or enable Cloudflare Bot Fight Mode in production.
3. **Preserve Evidence:** Snapshot `edge` access logs, Prometheus request-rate graphs, and `eduad_queue_depth`.
4. **Remediate:** Block offending IPs/user-agents at the edge or suspend abusive authenticated accounts if scraping uses valid tokens.
5. **Recover:** Watch request rate return below baseline and confirm `5xx` error rate remains `0`.
6. **Communicate:** Share traffic spike summary and any temporary rate-limit adjustments with product/support.

### `QueueBacklogHigh` (`eduad_queue_depth` > 25 for 2m)
1. **Triage:** Check `docker compose ps` to confirm `worker` and `redis` are healthy, and inspect `docker compose logs --tail=100 worker` for crashed or stalled jobs.
2. **Contain:** Scale workers horizontally (`docker compose up -d --scale worker=3`) or pause non-critical batch load if Redis memory approaches `maxmemory` (`128mb`).
3. **Preserve Evidence:** Record `redis-cli LLEN rq:queue:video_jobs`, worker logs, and Postgres `jobs` status counts (`RESERVED`, `QUEUED`, `RUNNING`, `FAILED`).
4. **Remediate:** Restart unhealthy workers, verify lease expiration (`JOB_LEASE_TTL_SECONDS=180`) and retry behavior, and fix any failing downstream task logic.
5. **Recover:** Confirm `eduad_queue_depth` drains below `25` and run `scripts/reconcile_credits.py --dry-run` to ensure zero unrefunded `FAILED` jobs remain.
6. **Communicate:** Notify support if job wait times exceeded SLA and confirm recovery once backlog clears.

## 4. Alert Notification Setup & Simulation Drill

The local `default-log` Alertmanager receiver intentionally has no external integration. It starts without service credentials; alerts remain visible in Prometheus and Alertmanager while running locally.

### Add Slack or PagerDuty in a Deployment
Store notification credentials in the deployment secret manager. Alertmanager does not expand arbitrary environment variables inside its YAML config, so do not add `${SLACK_WEBHOOK_URL}` or `${PAGERDUTY_ROUTING_KEY}` as literal config values. If the deployment exposes secrets as environment variables, have its startup wrapper write them to permission-restricted temporary files and mount those files read-only into Alertmanager. Configure the file-backed PagerDuty `routing_key_file` or Slack `api_url_file` field supported by the pinned Alertmanager version. Keep credentials out of the image, repository, ordinary Compose environment, and logs. [Alertmanager configuration reference](https://prometheus.io/docs/alerting/latest/configuration/)

Add named receivers in `monitoring/prometheus/alertmanager.yml`, route by the alert labels already defined here, and validate the config with `amtool check-config` before reloading or restarting Alertmanager. A useful starting route is `severity=critical` to PagerDuty and `severity=warning` to Slack. Do not paste production URLs or keys into this repository.

### Simulate an Incident
1. Start the monitoring profile: `docker compose --profile monitoring up -d --build`.
2. Check Prometheus targets at <http://127.0.0.1:9090/targets> and confirm `api` is up.
3. Run `./scripts/fire_incident.sh`. It sends sustained invalid-token traffic through Nginx. The API request rate is capped at the proxy limit, so the demo volume alert is configured above 8 requests per second rather than above the inaccessible 15 requests per second.
4. Watch <http://127.0.0.1:9090/alerts> and the **EduAd Studio — Ops & Security Overview** dashboard at <http://127.0.0.1:3001>.

The incident script requires at least 65 seconds of traffic so the one-minute `for` window can elapse. It does not modify Redis, job data, or user credits.

## 5. Known Limitations

1. **Local edge vs. Cloudflare Free WAF:** Local Compose enforces rate limiting and security headers on Nginx only; Cloudflare Free WAF / Bot Fight Mode is a production-deployment target and is not deployed locally.
2. **Shared `eduad_app` RLS boundary:** PostgreSQL Row-Level Security relies on transaction-local session settings (`set_config(..., true)`) controlled by the shared `eduad_app` role, so it protects against missed tenant filters in trusted application code, not compromised application DB credentials or SQL injection.
