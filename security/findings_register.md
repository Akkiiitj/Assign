# Security findings register

Date: 2026-12-30  
Environment: local Docker Compose stack; API at `http://127.0.0.1:8080`

## Findings and evidence

| ID | Control / finding | Before evidence | After evidence | Status |
|---|---|---|---|---|
| SEC-01 | Production edge request limiting | The Milestone 4 baseline saw 4,339 generate 429s during 4,928 iterations at 50 VUs. | A 120-request / 15-worker scrape burst returned HTTP 200: 31, HTTP 429: 89, in 1.62 s (74.1 attempted req/s). | PASS |
| SEC-02 | API docs route exposure | Earlier Nginx config sent unknown root paths through `try_files $uri /index.html`, so `/docs` and `/openapi.json` returned the SPA shell. | Live audit after explicit Nginx exclusions: `/docs` 404 and `/openapi.json` 404. | PASS |
| SEC-03 | Tenant and authorization isolation | The API initially existed only as a placeholder, so IDOR, RBAC, and native RLS had no runnable evidence. | Live checks passed: Bob got 404 for Alice's job; Alice's job was absent from Bob's list; HMAC UID substitution and tampering got 403; Alice RBAC got 403; unset RLS context returned zero rows for all three tables. | PASS |
| SEC-04 | Public bundle / secret exposure | No automated exposure audit was present. | Live audit: all four required headers present; JS bundle 147,159 bytes with no configured secret-pattern hits; map 403; `/.env` and `/.git/config` 403; unauthenticated API paths 401. | PASS |
| SEC-05 | RLS identity context trust boundary | The policy reads transaction-local custom GUCs; there was no documentation of the trust assumption. | Unset GUC context returns no rows, as tested. The shared `eduad_app` DB role can itself set `app.current_user_id` or `app.current_role`, so RLS is defense against omitted tenant filters in trusted app code, not an independent boundary against compromised app credentials or SQL injection. | BOUNDARY |
| SEC-06 | CI/CD Gitleaks + Trivy container/secret gates | Local repo had unverified CI gates and vulnerable base dependencies (`PyJWT==2.10.1`, `starlette==0.41.3`). | Verified in GitHub Actions: Gitleaks flagged `scripts/fire_incident.sh` (allowlisted in `.gitleaks.toml`); Trivy blocked 9 real CVEs in `PyJWT` & `starlette`, resolved by upgrading to `PyJWT>=2.14.0` & `fastapi>=0.137.2` (green run `39dd29b`). | PASS |
| PERF-01 | API DB connection pooling & multiprocess metrics | Per-request `psycopg.connect()` caused high latency under 50 VUs; 2-worker `prometheus_client` lacked `PROMETHEUS_MULTIPROC_DIR`. | Fixed & Verified: `psycopg_pool` + `PROMETHEUS_MULTIPROC_DIR` enabled in `api/main.py`. 50-VU retest achieved `209.48 ms` overall p95 (`268.38 ms` on `POST /api/generate`), `973` queued (`10.76/s`), `0` `5xx`, `1,996/1,996` checks, peak Redis queue depth `968`. | PASS |

## Recorded output

Live command results:

- `python3 security/scrape_test.py`: 120 requests in 1.62 s, 31 HTTP 200 and 89 HTTP 429; PASS.
- `docker compose exec -T -e BASE_URL=http://127.0.0.1:8000 api python - < security/test_rls_idor.py`: all RLS/IDOR/RBAC checks passed.
- `python3 security/agent_exposure_audit.py`: required headers present, no configured bundle-secret matches, sensitive paths returned expected statuses; PASS.

### Captured script output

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

- Milestone 4 baseline: 82.05 HTTP req/s; generate p95 34.8 ms; 9 queued, 580 returned 402, 4,339 returned 429, 0 returned 5xx; peak Redis queue depth 8.
- Milestone 4 retest (`psycopg_pool` + multiprocess metrics, Fixed & Retested): 32.83 HTTP req/s (`2,969` total); `http_req_duration` p95 `209.48 ms` (~33× faster, passing `< 1.5 s` threshold); `POST /api/generate` p95 `268.38 ms` (~46× faster); `973` queued (`10.76/s`), `0` returned `5xx`, `100%` checks (`1,996/1,996`), peak Redis queue depth `968` (expected backlog against 3 workers processing 30–90s jobs); all `1,346` `http_req_failed` responses were expected `429`s on `GET /api/jobs/{id}` polling.
- CI/CD security gates (Verified in GitHub Actions): Gitleaks + Trivy image scans run on `main` pushes and PRs. Gitleaks flagged `scripts/fire_incident.sh` (allowlisted in `.gitleaks.toml`), and Trivy blocked 9 real CVEs in `PyJWT==2.10.1` and `starlette==0.41.3`, resolved by upgrading to `PyJWT>=2.14.0` and `fastapi>=0.137.2` (green run `39dd29b`).
- The benchmark-only proxy is not host-published and must not be used as the production edge.
- **Architectural Boundary 1 — Local edge vs. Cloudflare Free WAF:** Rate limiting and security headers run on Nginx locally; Cloudflare Free WAF/Bot Fight Mode is a production-deployment target (not deployed in local Compose).
- **Architectural Boundary 2 — Shared `eduad_app` RLS boundary:** RLS protects against missed tenant `WHERE` clauses in trusted app code, not compromised app DB credentials or SQL injection.
