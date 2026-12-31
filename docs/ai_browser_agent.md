# AI Browser Agent & Unauthorized Exposure Assessment

## Question
If an AI browser agent or an unauthorized user interacts with a web application, how would you determine what they can see, what they can access, what they can extract, and what controls would reduce that risk?

## 1. What They Can See (Reconnaissance & Static Exposure)
Audited with `security/agent_exposure_audit.py`:
- **Public UI & headers:** Required headers (`X-Content-Type-Options`, `X-Frame-Options`, `Content-Security-Policy`, `Referrer-Policy`) are enforced on `/`.
- **Frontend JS bundle:** Zero matches for configured secret patterns (AWS keys, private keys, JWT literals, internal prompt tags, `http://localhost:8000`).
- **Hidden artifacts & API schema:** `/.env`, `/.git/config`, and `*.js.map` are blocked, and `/docs` and `/openapi.json` return **`404`**, preventing automated schema harvesting.

## 2. What They Can Access (Auth, Authorization & Tenant Isolation)
Audited with `security/test_rls_idor.py` against the live pooled API:
- **IDOR prevention:** Bob requesting Alice's job ID gets **`404`**; Alice's job never appears in Bob's list.
- **Signed URL binding:** HMAC download signatures are bound to `job_id`, `user_id`, and expiration; substitution or tampering returns **`403`**.
- **RBAC:** Non-admin access to `/api/admin/jobs` is denied.
- **Fail-closed RLS:** Queries on `users`, `jobs`, and `credit_ledger` return zero rows when `app.current_user_id` is unset.

## 3. What They Can Extract (Scraping & Bulk Access)
Tested with `security/scrape_test.py` (controlled burst of 120 requests):
- Nginx rate limiting returned **31 HTTP `200`** and throttled **89 HTTP `429`**, limiting single-IP extraction without exposing internal database or Redis ports.

## 4. What Edge/WAF Controls Can and Cannot Stop
- **Can stop:** High-rate single-IP bursts, unauthenticated schema discovery, missing-header leaks, and common bot signatures.
- **Cannot stop:** Slow, low-rate scraping below the threshold, distributed residential proxy farms rotating IPs, or abuse by a valid authenticated account. Those require per-account quotas, behavioral anomaly detection, and server-side RBAC/RLS.
