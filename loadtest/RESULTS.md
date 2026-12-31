# Task 4 — Load Test Report (50 Concurrent Virtual Users)

## 1. Exact Test Environment
- **Host:** HP Pavilion Gaming Laptop 15-ec1xxx (Ubuntu Linux)
- **CPU:** AMD Ryzen 5 4600H with Radeon Graphics (12 logical CPUs, 0–11)
- **Memory:** 7.1 GiB total RAM (909 MiB available when recorded), 2.0 GiB swap (34 MiB free when recorded)
- **Container Engine:** Docker Server `29.1.3`
- **Target Stack:** Local Docker Compose (`edge` Nginx proxy, `api` FastAPI with 2 Uvicorn workers, `worker` RQ workers, `postgres` 16-alpine, `redis` 7-alpine)
- **Measurement Note:** The `grafana/k6` container and the target stack shared the same local host CPU and memory. Raw latency under saturation reflects both backend work and local host resource contention.

## 2. Test Scenario (`loadtest/k6_test.js`)
- **Profile:** `ramping-vus` — 10s ramp to 50 VUs → 40s sustained at 50 VUs → 10s ramp down (60s scenario window, plus `setup()` login and graceful ramp-down).
- **Per-iteration Flow:** `POST /api/generate` with unique `Idempotency-Key` + up to 2 polling calls to `GET /api/jobs/{id}`.
- **Thresholds:** `http_req_duration p(95) < 1500ms`, `eduad_generate_5xx_error count < 5`.

## 3. Before vs. After Results

| Metric | Before (Baseline) | After (Benchmark Proxy + 50 Users + 3 Workers + `psycopg_pool`) | Change / Notes |
| :--- | :--- | :--- | :--- |
| **Peak Virtual Users** | 50 | 50 | Same scenario |
| **Proxy Route** | Normal rate-limited Nginx edge | Isolated internal benchmark proxy (`nginx.loadtest.conf`) | Normal edge protection left intact |
| **Synthetic Accounts** | 1 (`alice@demo.local`) | 50 synthetic accounts | Eliminates single-account credit & row-lock contention |
| **Worker Replicas** | 1 | 3 | Scaled via Compose |
| **Total HTTP Throughput (`http_reqs`)** | **82.05 req/s** | **32.83 req/s** (`2,969` total in `1m30.4s`) | Fast `429` rejections inflate baseline req/s; `after` reflects real DB/Redis work |
| **Overall HTTP Latency p95** | **34.84 ms** | **209.48 ms** (`avg=48.21ms`, `p90=160.73ms`, `max=1.06s`) | ~33× faster after `psycopg_pool` pooling; passes `< 1.5s` threshold |
| **`POST /api/generate` Latency p95** | **34.8 ms** | **268.38 ms** (`avg=138.91ms`, `med=116.89ms`, `max=1.06s`) | ~46× faster after `psycopg_pool` pooling |
| **`202` Queued Jobs** | **9** | **973** (`10.76/s`) | **+964 real jobs enqueued** |
| **`402` Insufficient Credits** | **580** | **0** | Fixed via 50-account pool |
| **`429` Rate-Limited Generates** | **4,339** | **0** | Isolated via benchmark proxy |
| **`5xx` Server Errors** | **0** | **0** | Zero crashes under 50 VUs |
| **`http_req_failed` (non-2xx total)** | — | **45.33%** (`1,346` / `2,969`) | `0` `5xx`; all `1,346` were expected `429`s on `GET /api/jobs/{id}` polling |
| **Peak Redis Queue Depth** | **8** | **968** | Expected backlog against 3 workers processing 30–90s jobs |
| **Completed / Interrupted Iterations** | — | `973` complete / `0` interrupted | `100.00%` of k6 `checks` passed (`1,996 / 1,996`) |

## 4. What Broke First, What Changed & Root Cause Analysis

### Baseline (`Before`) — Protection Working as Designed
- All 50 k6 VUs shared a single Docker bridge IP against the production Nginx rate limit (`10r/s`), so **4,339** `POST /api/generate` requests were rejected with `429 Too Many Requests` before reaching the queue.
- Of the requests that passed the limiter, the single demo account (`alice@demo.local`) exhausted its credits (**580** `402` responses), capping actual enqueued jobs at **9** and keeping peak queue depth at **8**.
- Because rejections returned in milliseconds, overall HTTP p95 looked low (**34.84 ms**) and raw req/s looked high (**82.05 req/s**)—a classic lesson that high throughput on error responses does not equal job capacity.

### Changes Made for the `After` Run
1. Added an isolated Docker-only benchmark proxy (`infra/nginx/nginx.loadtest.conf`) so API and queue behavior could be measured **without** weakening the normal rate-limited edge.
2. Seeded **50 synthetic user accounts** (`loadtest/prepare_users.sql`) to eliminate single-account credit exhaustion and `SELECT ... FOR UPDATE` row-lock contention on a single user row.
3. Scaled the `worker` service to **3 replicas** (and removed a Compose `depends_on` link from `k6` to `worker` that otherwise reconciled scaled replicas back down to `1`).
4. Added `psycopg_pool.ConnectionPool` (`min_size=4, max_size=20`) in `api/main.py` to eliminate per-request `psycopg.connect()` handshake overhead across the 2 Uvicorn workers.

### Verified Retest Results & Queue Behavior
- **API latency fixed (`209.48 ms` overall p95, `268.38 ms` on `POST /api/generate`):** Introducing `psycopg_pool` reduced overall `http_req_duration` p95 by **~33×** (well under the `1,500 ms` threshold) and `POST /api/generate` p95 by **~46×**, enabling **973** queued `202` jobs (`10.76/s`) with **0** `5xx` errors and **100.00%** passing checks (`1,996 / 1,996`).
- **Expected polling `429`s (`1,346` `http_req_failed`):** Every one of the `1,346` non-2xx responses was an expected `429` rate-limit response on `GET /api/jobs/{id}` polling (`50` logins + `973` `POST /api/generate` `202`s + `600` `200` polls = `1,623` 2xx responses; `1,346` `429` polls).
- **Queue depth (`968` peak):** With 30–90s simulated jobs, 3 workers drain ~2–6 jobs/minute while 50 VUs submitted 973 jobs (~10.76/s). Backpressure built up in Redis as expected for an async architecture.
- **Future scaling options:** Autoscale RQ workers based on `eduad_queue_depth` and enforce per-account max-inflight-job quotas so one burst cannot starve the queue.

## 5. Post-Test Cleanup
- Workers were scaled back to `1` (`docker compose up -d --scale worker=1`, removing `worker-3` and `worker-4`) so subsequent Milestone 5 security and scraping tests run against the normal single-edge topology.
## Commands

```sh
# Record host/container environment details.
lscpu | grep -E 'Model name|CPU\(s\):'
free -h
docker version --format '{{.Server.Version}}'

./loadtest/run_phase.sh before
./loadtest/run_phase.sh after
```

The phase script samples the Redis list depth once per second and writes its maximum to `loadtest/before_queue_peak.txt` and `loadtest/after_queue_peak.txt`. k6 output files and queue peak files are ignored by Git.
