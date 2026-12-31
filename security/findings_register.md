# Security Findings Register & Visual Assessment

Date: 2026-12-31  
Environment: local Docker Compose stack (`http://127.0.0.1:8080`, `edge` proxy) and GitHub Actions CI (`39dd29b`)

## Attack Surface Map

| Surface | Exposure / Binding | Routes, Objects & Roles | Controls |
| :--- | :--- | :--- | :--- |
| **Edge Proxy & SPA** | `127.0.0.1:8080` (`edge` Nginx) | `/`, `/assets/*.js` (public SPA); `/.env`, `/.git/config`, `*.map`, `/docs`, `/redoc`, `/openapi.json` | Security headers (`nosniff`, `DENY`, `CSP`, `Referrer-Policy`), dotfiles/`*.map` `403`, `/docs`/`/openapi.json` `404`, `limit_req` (`2r/s` auth, `10r/s` API) |
| **API Service** | Internal `edge`/`app` bridge (`api:8000`) | `POST /api/auth/login`, `GET /api/me`, `POST /api/generate`, `GET /api/jobs`, `GET /api/jobs/{id}`, `GET /api/jobs/{id}/download`, `GET /api/credits/ledger`, `GET /api/admin/jobs` | JWT (`HS256`), `user` vs. `admin` RBAC, `Idempotency-Key`, HMAC-signed artifact URLs (`uid`/`exp`/`sig`), `psycopg_pool` |
| **Database (`postgres`)** | `internal: true` Docker network (no host port) | `users`, `jobs`, `credit_ledger`, `auth_lookup_by_email` | `eduad_app` (`NOSUPERUSER`, `NOBYPASSRLS`), `FORCE ROW LEVEL SECURITY`, append-only `credit_ledger` trigger |
| **Queue & Worker** | `internal: true` Docker network (no host port) | Redis `video_jobs`, RQ `tasks.process_video_job`, `PROPRIETARY_PROMPT_TEMPLATES`, `/var/lib/eduad/artifacts` | Private internal network, `read_only: true`, `cap_drop: ALL`, `no-new-privileges: true`; prompts never written to artifacts or DB |
| **Monitoring** | `127.0.0.1:9090` (Prometheus), `127.0.0.1:3001` (Grafana) | `/metrics` (internal scrape), Alertmanager (`internal` only), Grafana UI (`GF_USERS_ALLOW_SIGN_UP=false`) | Admin credentials in `.env`; no secrets in dashboards or Alertmanager YAML |
| **CI/CD Pipeline** | GitHub Actions (`main` pushes & PRs) | `.github/workflows/devsecops.yml` | Gitleaks, frontend `dist/` bundle guard, `pip-audit`, Trivy image scan |

## Visual Security Assessment (Asset → Threat → Control → Evidence)

```mermaid
flowchart LR
    subgraph Assets
        A1["Public Edge & Frontend SPA (:8080)"]
        A2["FastAPI Endpoints (/api/*, /admin/*)"]
        A3["PostgreSQL (users, jobs, credit_ledger)"]
        A4["Private Artifacts & Prompt Templates"]
        A5["Repo & Container Images (CI/CD)"]
    end

    subgraph Threats
        T1["High-rate scraping & dotfile/map probing"]
        T2["IDOR, privilege escalation & HMAC tampering"]
        T3["Cross-tenant data leak / ledger mutation"]
        T4["Source/prompt leak & CVE/secret exposure"]
    end

    subgraph Controls
        C1["Nginx 10r/s + 2r/s limits, CSP/headers, /docs=404"]
        C2["JWT RBAC, owner checks & HMAC UID/exp binding"]
        C3["FORCE RLS + eduad_app NOBYPASSRLS + append-only trigger"]
        C4["CI Gitleaks, dist/ bundle guard & Trivy CRITICAL/HIGH gate"]
    end

    subgraph Evidence
        E1["scrape_test.py (31x 200, 89x 429) & agent_exposure_audit.py"]
        E2["test_rls_idor.py (404 IDOR, 403 HMAC/RBAC, 0 RLS rows)"]
        E3["reconcile_credits.py --dry-run (0 unrefunded) & k6 209.48ms p95"]
        E4["GitHub Actions: Gitleaks/Trivy blocked CVEs -> green 39dd29b"]
    end

    A1 --> T1 --> C1 --> E1
    A2 --> T2 --> C2 --> E2
    A3 --> T3 --> C3 --> E3
    A4 --> T4
    A5 --> T4 --> C4 --> E4
```

*(Editable source: [docs/security_assessment.mmd](../docs/security_assessment.mmd))*

## Findings and Evidence Register

| ID | Severity | Affected asset | Control / finding | Business impact | Before evidence | Recommended fix | Owner | After / retest result | Status |
|---|---|---|---|---|---|---|---|---|---|
| SEC-01 | Medium | Nginx `edge` (`/api/*`) | Production edge request limiting | Unthrottled API bursts allow automated scraping, credential stuffing, and queue exhaustion. | Milestone 4 baseline saw 4,339 generate `429`s at 50 VUs; no standalone scrape verification existed. | Enforce Nginx `limit_req_zone` (`10r/s` API, `2r/s` auth) and verify with `scrape_test.py`. | Platform / Edge | `scrape_test.py` (120 reqs / 15 workers in 1.62 s): HTTP `200`: 31, HTTP `429`: 89. | PASS |
| SEC-02 | Medium | Nginx `edge` (`/docs`, `/openapi.json`) | API docs route exposure | Exposing Swagger/OpenAPI schemas makes automated endpoint discovery trivial for bots/agents. | Earlier Nginx `try_files $uri /index.html` returned the SPA shell on `/docs` and `/openapi.json`. | Disable FastAPI docs (`docs_url=None`, `redoc_url=None`) and return `404` explicitly in Nginx. | Platform / Edge | Live audit (`agent_exposure_audit.py`): `/docs` -> `404`, `/openapi.json` -> `404`. | PASS |
| SEC-03 | High | FastAPI & Postgres (`users`, `jobs`, `credit_ledger`, artifacts) | Tenant & authorization isolation (IDOR, RBAC, HMAC, RLS) | Cross-tenant data exposure, unauthorized admin access, or forged artifact downloads. | API initially had no runnable multi-tenant isolation or RLS verification. | Enforce JWT checks, owner-scoped SQL, HMAC `(job_id, uid, exp)` URLs, and `FORCE ROW LEVEL SECURITY`. | Backend / Security | `test_rls_idor.py`: Bob got `404` on Alice's job, absent from list; HMAC tampering `403`; non-admin RBAC `403`; unset RLS returned 0 rows on all 3 tables. | PASS |
| SEC-04 | High | Frontend bundle & dotfiles (`dist/`, `/.env`, `/.git`) | Public bundle / secret exposure & headers | Leaked secrets, source maps, or missing headers enable client-side compromise and IP/prompt leakage. | No automated exposure audit verified the built JS bundle, source maps, or security headers. | Disable source maps, enforce CSP/headers in Nginx, block dotfiles/`*.map`, and audit with `agent_exposure_audit.py`. | Frontend / Edge | Headers present (`NONE` missing); JS bundle `147,159` bytes (`NONE` leaks); `*.js.map`, `/.env`, `/.git/config` `403`; unauth API `401`. | PASS |
| SEC-05 | Info (Boundary) | Postgres (`eduad_app` role) | RLS identity context trust boundary | Clarifies scope: SQL injection or compromised `eduad_app` credentials could set custom GUCs. | Unset GUC context failed closed (0 rows), but trust boundary wasn't documented. | Document `eduad_app` GUC trust boundary and keep parameterized queries (`psycopg` `%s`) everywhere. | Backend / Security | Verified fail-closed behavior (`0` rows unset); architectural boundary documented below. | BOUNDARY |
| SEC-06 | High | CI/CD (`devsecops.yml`, `api/requirements.txt`) | CI/CD Gitleaks + Trivy container & secret gates | Shipping vulnerable dependencies (`PyJWT`, `starlette`) or leaked tokens to production. | Local repo had unverified CI gates and vulnerable deps (`PyJWT==2.10.1`, `starlette==0.41.3`). | Run Gitleaks, bundle guard, and blocking Trivy `CRITICAL,HIGH` scans in GitHub Actions; upgrade vulnerable packages. | Security / CI | Verified in GitHub Actions: Gitleaks flagged `scripts/fire_incident.sh` (allowlisted in `.gitleaks.toml`); Trivy blocked 9 real CVEs in `PyJWT` & `starlette`, resolved by upgrading to `PyJWT>=2.14.0` & `fastapi>=0.137.2` (green run `39dd29b`). | PASS |
| PERF-01 | High | `api/main.py` (`uvicorn` 2 workers) | API DB connection pooling & multiprocess metrics | Per-request `psycopg.connect()` caused high tail latency; 2-worker Prometheus counters reset per worker. | Pre-pool 50-VU run crossed the 1.5 s latency threshold; worker counters lacked `PROMETHEUS_MULTIPROC_DIR`. | Add `psycopg_pool.ConnectionPool` (`min_size=4, max_size=20`) and enable `PROMETHEUS_MULTIPROC_DIR`. | Backend / SRE | Fixed & Verified: 50-VU retest achieved `209.48 ms` overall p95 (`268.38 ms` on `POST /api/generate`), `973` queued (`10.76/s`), `0` `5xx`, `1,996/1,996` checks, peak Redis queue depth `968`. | PASS |

## CI/CD Release Gate Policy (Block vs. Warn)

Configured in [.github/workflows/devsecops.yml](../.github/workflows/devsecops.yml):

| Check | Tool / Step | Scope | Policy | Behavior |
| :--- | :--- | :--- | :--- | :--- |
| **Secret Scan** | `gitleaks/gitleaks-action@v2` | Full git history (`fetch-depth: 0`) | **Blocking** | Fails pipeline on any unallowlisted secret match |
| **Production Bundle Guard** | `VITE_API_BASE_URL=/api npm run build` + `grep` / `find` | `frontend/dist/` | **Blocking** | Fails pipeline if `http://localhost`, `http://127.0.0.1`, or `*.map` appear in `dist/` |
| **Container Vulnerability Scan (High/Critical)** | `aquasecurity/trivy-action@v0.36.0` | `eduad-api:ci`, `eduad-worker:ci` | **Blocking** (`exit-code: "1"`) | Fails pipeline on fixable `CRITICAL` or `HIGH` CVEs |
| **Container Vulnerability Scan (Medium)** | `aquasecurity/trivy-action@v0.36.0` | `eduad-api:ci`, `eduad-worker:ci` | **Warning only** (`continue-on-error: true`) | Reports `MEDIUM` fixable CVEs without blocking merge |
| **Python Dependency Audit** | `pip-audit` | `api/requirements.txt`, `worker/requirements.txt` | **Warning only** (`continue-on-error: true`) | Surfaces advisory notices in CI logs without blocking merge |

## Recorded Live Output

- `python3 security/scrape_test.py`: 120 requests in 1.62 s, 31 HTTP 200 and 89 HTTP 429; PASS.
- `docker compose exec -T -e BASE_URL=http://edge:8080 api python - < security/test_rls_idor.py`: all RLS/IDOR/RBAC checks passed.
- `python3 security/agent_exposure_audit.py`: required headers present, no configured bundle-secret matches, sensitive paths returned expected statuses; PASS.

### Captured Script Output

```text
Controlled scrape: 120 requests in 1.62s (74.1 req/s)
  HTTP 200: 31
  HTTP 429: 89
[PASS] Edge rate limiter mitigated the controlled scrape burst.
```

```text
[PASS] Alice created job 05ec6e17-d934-43b3-a581-0066e43e23f5
[PASS] Idempotency replay returned the same job without a second reservation
[PASS] Bob received 404 for Alice's job ID
[PASS] Alice's job is absent from Bob's tenant-scoped job list
[PASS] Download HMAC is bound to Alice's user ID; Bob substitution and tampering return 403
[PASS] RBAC denied Alice and allowed the admin account
[PASS] Native RLS returned zero rows on users/jobs/credit_ledger with context unset

ALL RLS/IDOR/RBAC SECURITY CHECKS PASSED.
```

```text
=== AI Browser Agent & Exposure Audit: http://127.0.0.1:8080 ===

[GET /] HTTP 200; missing security headers: NONE
JS bundles discovered: ['/assets/index-B1DlSywM.js']
  /assets/index-B1DlSywM.js: HTTP 200, 147159 bytes, leaks: NONE
  /assets/index-B1DlSywM.js.map: HTTP 403 (expected 403/404)

Sensitive / unauthenticated route checks:
  /.env            -> HTTP 403
  /.git/config     -> HTTP 403
  /api/me          -> HTTP 401
  /api/jobs        -> HTTP 401
  /api/admin/jobs  -> HTTP 401
  /docs            -> HTTP 404
  /openapi.json    -> HTTP 404

[PASS] Public bundle, headers, dotfiles, source maps, and unauthenticated routes are guarded.
```

## Notes & Architectural Boundaries

- **Milestone 4 baseline:** 82.05 HTTP req/s; generate p95 34.8 ms; 9 queued, 580 returned 402, 4,339 returned 429, 0 returned 5xx; peak Redis queue depth 8.
- **Milestone 4 retest (`psycopg_pool` + multiprocess metrics, Fixed & Verified):** 32.83 HTTP req/s (`2,969` total); `http_req_duration` p95 `209.48 ms` (~33× faster, passing `< 1.5 s` threshold); `POST /api/generate` p95 `268.38 ms` (~46× faster); `973` queued (`10.76/s`), `0` returned `5xx`, `100%` checks (`1,996/1,996`), peak Redis queue depth `968` (expected backlog against 3 workers processing 30–90s jobs); all `1,346` `http_req_failed` responses were expected `429`s on `GET /api/jobs/{id}` polling.
- **CI/CD security gates (Verified in GitHub Actions):** Gitleaks + Trivy image scans run on `main` pushes and PRs. Gitleaks flagged `scripts/fire_incident.sh` (allowlisted in `.gitleaks.toml`), and Trivy blocked 9 real CVEs in `PyJWT==2.10.1` and `starlette==0.41.3`, resolved by upgrading to `PyJWT>=2.14.0` and `fastapi>=0.137.2` (green run `39dd29b`).
- The benchmark-only proxy (`infra/nginx/nginx.loadtest.conf`) is not host-published and must not be used as the production edge.
- **Architectural Boundary 1 — Local edge vs. Cloudflare Free WAF:** Rate limiting and security headers run on Nginx locally; Cloudflare Free WAF/Bot Fight Mode is a production-deployment target (not deployed in local Compose).
- **Architectural Boundary 2 — Shared `eduad_app` RLS boundary:** RLS protects against missed tenant `WHERE` clauses in trusted app code, not compromised app DB credentials or SQL injection.
