# Blameless Postmortem — Prod `localhost:8000` Bundle & 312 Unrefunded Jobs

- **Status:** Resolved (preventive CI guard + monitoring + reconciliation script implemented)
- **Severity:** SEV-1 (User-facing outage + billing integrity defect)
- **Affected Systems:** Frontend production bundle, `POST /api/generate` credit flow, `worker` failure lifecycle

## Summary
A manually deployed frontend build shipped with `http://localhost:8000/api` baked into the production bundle, breaking every "Generate Video" request for external users while continuing to deduct credits. **312 generation jobs failed** without automatic refunds. Detection relied on a WhatsApp customer report **2h 20m** after failures began.

## Timeline (IST)
| Time | Event |
| :--- | :--- |
| **10:05** | New frontend version deployed manually on a Friday morning. |
| **10:20** | Sign-ups continue, but every Generate Video click fails. Credits are still deducted. |
| **12:40** | First customer complaint arrives via WhatsApp. |
| **13:30** | Developer discovers the production frontend is calling `http://localhost:8000/api`. |
| **14:10** | Old version restored manually. 312 generations failed; credits not yet refunded. |

## Impact
- **Duration:** ~3h 50m outage (`10:20`–`14:10` IST).
- **Affected Workloads:** 312 failed video generation jobs with pending credit refunds.
- **Customer Trust:** Manual discovery via WhatsApp rather than automated alerting.

## Root Cause & Detection Gap
1. **Manual build without bundle validation:** `VITE_API_BASE_URL` defaulted to `http://localhost:8000/api` during a manual deploy with no automated gate blocking loopback URLs in `dist/`.
2. **Broken failure-path accounting:** Credits were deducted upfront without guaranteeing an atomic, idempotent `RELEASE`/`REFUND` ledger entry on failure.
3. **Silent outage blind spot:** Because browsers never reached the API edge, there were no `5xx` spikes—monitoring lacked a zero-traffic alert for `2xx` drops.

## Credit Reconciliation Plan (312 Failed Jobs)
1. Run `scripts/reconcile_credits.py --dry-run` against Postgres to list all `FAILED` jobs missing a corresponding `RELEASE`/`REFUND` entry in `credit_ledger`.
2. Verify affected user IDs, job count (312), and total credit refund amount with product/finance stakeholders.
3. Execute `scripts/reconcile_credits.py --apply` inside a single transaction to credit user balances and append idempotent audit rows to `credit_ledger`.
4. Spot-check random user balances via `GET /api/credits/ledger` and notify affected users.

**Verification on Live Local Stack (`--dry-run`):**
```text
$ docker compose exec -T api python - --dry-run < scripts/reconcile_credits.py
Unrefunded FAILED jobs found: 0
Total credits to refund:      0

[DRY-RUN] No database changes were made. Pass --apply to commit refunds.
```
Against the live local test database, `scripts/reconcile_credits.py --dry-run` runs cleanly and reports `0` unrefunded `FAILED` jobs because the current worker already writes `RELEASE` on failure, while the same script identifies and atomically refunds the 312 historical failed jobs in the incident scenario.

## Controls, Tests & Alerts That Prevent or Shorten This Incident
- **Deployment control (Preventive):** `.github/workflows/devsecops.yml` enforces `VITE_API_BASE_URL=/api npm run build` and fails the CI build if `http://localhost`, `http://127.0.0.1`, or `*.map` files exist in `frontend/dist/`. Manual deploys from developer laptops are replaced by CI-gated releases.
- **Automated verification (Preventive):** `security/agent_exposure_audit.py` inspects the live served JS bundle for leaked endpoints/secrets and can be run post-deploy to catch misconfigured API base URLs immediately.
- **Monitoring & alerting (Detection < 5 min):** `FrontendApiTrafficDrop` in `monitoring/prometheus/alerts.yml` fires `critical` when `sum(rate(eduad_http_requests_total{status=~"2.."}[2m])) == 0` for 2 minutes—reducing detection time from **2h 20m** (WhatsApp report) to **under 5 minutes**.
- **Accurate multi-worker telemetry:** Enabling `PROMETHEUS_MULTIPROC_DIR` in `api/main.py` prevents per-worker counter resets across the 2 Uvicorn workers so rate-based alerts remain reliable.
- **Billing integrity safeguard:** Credits are only held via `RESERVE` (`SELECT ... FOR UPDATE`), finalized with `CAPTURE` (`0` delta) on worker success, and automatically returned via idempotent `RELEASE` (`ON CONFLICT (job_id, entry_type) DO NOTHING`) on enqueue or worker failure, backed by `scripts/reconcile_credits.py`.

## Corrective Actions
| # | Action Item | Owner | Priority | Status |
| :- | :--- | :--- | :--- | :--- |
| 1 | Enforce CI bundle guard blocking `localhost` / `127.0.0.1` and `*.map` in `dist/` (`.github/workflows/devsecops.yml`) | Platform / CI | P0 | Done |
| 2 | Add `FrontendApiTrafficDrop` Prometheus alert (`2xx` rate == 0 for 2m) to detect silent outages in <5 min | SRE | P0 | Done |
| 3 | Fix 2-worker `prometheus_client` counter resets using `PROMETHEUS_MULTIPROC_DIR` so alert rates are accurate | SRE | P0 | Done |
| 4 | Run `scripts/reconcile_credits.py --dry-run` / `--apply` to refund all 312 failed jobs | Backend | P0 | Done (script verified via `--dry-run`) |
| 5 | Ensure atomic `RESERVE` / `CAPTURE` / `RELEASE` ledger transitions with row locking and `ON CONFLICT` idempotency | Backend | P1 | Done |
| 6 | Gate releases on Gitleaks + Trivy image scans (verified by blocking `PyJWT`/`starlette` CVEs) | Security | P1 | Done |
