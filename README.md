# EduAd Studio Lite

EduAd Studio Lite is a tenant-scoped, credit-backed asynchronous video ad generation platform built with FastAPI, RQ workers, PostgreSQL (with Row-Level Security and an append-only credit ledger), Redis, a React SPA behind an Nginx edge proxy, Prometheus/Alertmanager/Grafana observability, and a blocking DevSecOps GitHub Actions pipeline.

## Architecture & Trust Boundaries

![EduAd Studio System Architecture](docs/evidence/system_architecture.png)

- **Mermaid source:** [docs/architecture.mmd](docs/architecture.mmd)
- **Network segmentation (`docker-compose.yml`):** `postgres` and `redis` live on an `internal: true` Docker network with no host port bindings; only `edge` (`:8080`), `prometheus` (`:9090`), and `grafana` (`:3001`) bind to loopback (`127.0.0.1`).
- **Tenant & credit boundary:** FastAPI and RQ workers connect as the least-privilege `eduad_app` role (`NOBYPASSRLS`, no `UPDATE`/`DELETE` on `credit_ledger`) using transaction-scoped `set_config('app.current_user_id', ..., true)` and `SELECT ... FOR UPDATE` + `ON CONFLICT` idempotency.

## Setup & Rollback

### Local Setup

```sh
cp .env.example .env
# Replace every CHANGE_ME_... placeholder in .env with strong local secrets
docker compose up -d --build
```

Verify:
- App & Edge Proxy: <http://127.0.0.1:8080> (demo user: `alice@demo.local` / `DemoPass123!`)
- Monitoring profile (`docker compose --profile monitoring up -d --build`): <http://127.0.0.1:9090/alerts> (Prometheus) and <http://127.0.0.1:3001> (Grafana — **EduAd Studio — Ops & Security Overview**)

### Rollback

```sh
git checkout <previous-good-tag-or-commit>
docker compose up -d --build api worker edge
docker compose exec -T -e BASE_URL=http://edge:8080 api python - < security/test_rls_idor.py
```

See [docs/runbooks.md](docs/runbooks.md) for full incident response procedures (`FrontendApiTrafficDrop`, `AuthFailureSpike`, `AbnormalApiRequestVolume`, `QueueBacklogHigh`) and Slack/PagerDuty secret-file wiring.

## Evidence Index

| Deliverable | Path | Purpose |
| :--- | :--- | :--- |
| Load test report (50-VU k6 + `psycopg_pool`) | [loadtest/RESULTS.md](loadtest/RESULTS.md) | Baseline vs. retested `209.48 ms` overall p95 (`268.38 ms` generate p95), `973` queued, `0` `5xx` |
| Security findings register | [security/findings_register.md](security/findings_register.md) | Attack surface, Asset→Threat→Control→Evidence map, IDOR/RLS/HMAC checks, CI gate policy (`39dd29b`) |
| Security visual assessment | [docs/security_assessment.mmd](docs/security_assessment.mmd) | Mermaid Asset → Threat → Control → Evidence diagram (also rendered in findings register) |
| Blameless postmortem | [docs/postmortem.md](docs/postmortem.md) | `localhost:8000` bundle outage, IST timeline, 312-job reconciliation plan, 6 corrective actions |
| Credit reconciliation script | [scripts/reconcile_credits.py](scripts/reconcile_credits.py) | Idempotent `--dry-run` / `--apply` refund script for `FAILED` jobs missing `RELEASE`/`CAPTURE` |
| Operations & incident runbooks | [docs/runbooks.md](docs/runbooks.md) | Setup, rollback, 4 alert playbooks, Alertmanager configuration, known boundaries |
| AI browser agent exposure Q&A | [docs/ai_browser_agent.md](docs/ai_browser_agent.md) | Reconnaissance, access, extraction, and WAF capability analysis |
| System architecture & trust boundaries | [docs/evidence/system_architecture.png](docs/evidence/system_architecture.png) | Visual topology + trust boundaries ([Mermaid source](docs/architecture.mmd)) |
| Grafana dashboard screenshot | [docs/evidence/grafana_dashboard.png](docs/evidence/grafana_dashboard.png) | Live **EduAd Studio — Ops & Security Overview** panel capture |
| Alert firing screenshots | [docs/evidence/alert_firing.png](docs/evidence/alert_firing.png), [docs/evidence/alert_frontend_drop_firing.png](docs/evidence/alert_frontend_drop_firing.png) | Prometheus / Alertmanager firing captures (`./scripts/fire_incident.sh` and `FrontendApiTrafficDrop`) |
| CI Gitleaks block screenshot | [docs/evidence/ci_gitleaks_blocked.png](docs/evidence/ci_gitleaks_blocked.png) | Gitleaks red X catching the dummy token in `scripts/fire_incident.sh` |
| CI Trivy block screenshot | [docs/evidence/ci_trivy_blocked.png](docs/evidence/ci_trivy_blocked.png) | Trivy red X blocking 9 CVEs in `PyJWT` & `starlette` |
| CI green run screenshot | [docs/evidence/ci_green.png](docs/evidence/ci_green.png) | All-green GitHub Actions run (`39dd29b`) |
| Reconciliation dry-run screenshot | [docs/evidence/reconcile_dry_run.png](docs/evidence/reconcile_dry_run.png) | `scripts/reconcile_credits.py --dry-run` output (0 unrefunded jobs) |

## Load Test & Security Verification Commands

```sh
# Load test (baseline + isolated benchmark proxy)
./loadtest/run_phase.sh before
./loadtest/run_phase.sh after

# Security & tenant isolation checks
docker compose exec -T -e BASE_URL=http://edge:8080 api python - < security/test_rls_idor.py
python3 security/scrape_test.py
python3 security/agent_exposure_audit.py

# Credit reconciliation audit (read-only)
docker compose exec -T api python - --dry-run < scripts/reconcile_credits.py
```

## Known Limitations

1. **Local edge vs. Cloudflare Free WAF:** Local Compose enforces rate limiting and security headers on Nginx only; Cloudflare Free WAF / Bot Fight Mode is a production-deployment target and is not deployed locally.
2. **Shared `eduad_app` RLS boundary:** PostgreSQL Row-Level Security relies on transaction-local session settings (`set_config(..., true)`) controlled by the shared `eduad_app` role, so it protects against missed tenant filters in trusted application code, not compromised application DB credentials or SQL injection.

## AI-Tool Disclosure

- **AI tools used:** Antigravity / Gemini coding assistant.
- **What AI helped draft/debug:** Initial scaffolding for FastAPI endpoints, Nginx config, Prometheus alert rules, k6/security test scripts, and Markdown runbook/postmortem drafts.
- **Independently verified and executed by the author:**
  - Executed the 50-VU `k6` load tests and verified the `psycopg_pool` retest (`209.48 ms` overall p95, `268.38 ms` generate p95, `973` queued `202` jobs, `0` `5xx`, `1,996/1,996` checks, peak queue depth `968`).
  - Discovered and verified the 2-worker `prometheus_client` counter-reset issue and fixed multiprocess aggregation via `PROMETHEUS_MULTIPROC_DIR`.
  - Executed `security/test_rls_idor.py`, `security/scrape_test.py`, and `security/agent_exposure_audit.py` against the live Docker Compose stack.
  - Verified GitHub Actions CI gates (`.github/workflows/devsecops.yml`), resolving the Gitleaks allowlist for `scripts/fire_incident.sh` and upgrading `PyJWT>=2.14.0` and `fastapi>=0.137.2` after Trivy blocked 9 CVEs (green commit `39dd29b`).
