# Task 4 — Load Test Report (50 Concurrent Virtual Users)

## 1. Exact Test Environment
- **Host:** HP Pavilion Gaming Laptop 15-ec1xxx (Ubuntu Linux)
- **CPU:** AMD Ryzen 5 4600H with Radeon Graphics (12 logical CPUs, 0–11)
- **Memory:** 7.1 GiB total RAM (909 MiB available when recorded), 2.0 GiB swap (34 MiB free when recorded)
- **Container Engine:** Docker Server `29.1.3`
- **Target Stack:** Local Docker Compose (`edge` Nginx proxy, `api` FastAPI with 2 Uvicorn workers, `worker` RQ workers, `postgres` 16-alpine, `redis` 7-alpine)
- **Measurement Caveat:** The `grafana/k6` container and the target stack shared the same local host CPU and memory. Raw latency under saturation reflects both backend work and local host resource contention.

## 2. Test Scenario (`loadtest/k6_test.js`)
- **Profile:** `ramping-vus` — 10s ramp to 50 VUs → 40s sustained at 50 VUs → 10s ramp down (60s scenario window, plus `setup()` login and graceful ramp-down).
- **Per-iteration Flow:** `POST /api/generate` with unique `Idempotency-Key` + up to 2 polling calls to `GET /api/jobs/{id}`.
- **Thresholds:** `http_req_duration p(95) < 1500ms`, `eduad_generate_5xx_error count < 5`.

## 3. Before vs. After Results

| Metric | Before (Baseline) | After (Benchmark Proxy + 50 Users + 3 Workers) | Change / Notes |
| :--- | :--- | :--- | :--- |
| **Peak Virtual Users** | 50 | 50 | Same scenario |
| **Proxy Route** | Normal rate-limited Nginx edge | Isolated internal benchmark proxy (`nginx.loadtest.conf`) | Normal edge protection left intact |
| **Synthetic Accounts** | 1 (`alice@demo.local`) | 50 synthetic accounts | Eliminates single-account credit & row-lock contention |
| **Worker Replicas** | 1 | 3 | Scaled via Compose (`worker-1`, `worker-3`, `worker-4`) |
| **Total HTTP Throughput (`http_reqs`)** | **82.05 req/s** | **11.82 req/s** (`1,184` total in `1m40.2s`) | Fast `429` rejections inflate baseline req/s; `after` reflects real DB/Redis work |
| **Overall HTTP Latency p95** | **34.84 ms** | **6.86 s** (`avg=1.43s`, `med=37.49ms`, `max=12.44s`) | Crossed `1.5s` threshold (see Section 4) |
| **`POST /api/generate` Latency p95** | **34.8 ms** | **12.38 s** (`avg=4.31s`, `med=3.51s`, `max=12.44s`) | Baseline p95 is mostly fast 429 rejections; after p95 includes accepted backend work |
| **`202` Queued Jobs** | **9** | **380** (`3.79/s`) | **+371 real jobs enqueued** |
| **`402` Insufficient Credits** | **580** | **0** | Fixed via 50-account pool |
| **`429` Rate-Limited Generates** | **4,339** | **0** | Isolated via benchmark proxy |
| **`5xx` Server Errors** | **0** | **0** | Zero crashes under 50 VUs |
| **`http_req_failed` (non-2xx total)** | — | **24.57%** (`291` / `1,184`) | 0 were `eduad_generate_5xx_error` (non-2xx polling/other checks) |
| **Peak Redis Queue Depth** | **8** | **377** | Arrival rate far exceeded 3-worker drain rate |
| **Completed / Interrupted Iterations** | — | `371` complete / `13` interrupted | `100.00%` of k6 `checks` passed (`804 / 804`) |

## 4. What Broke First, What Changed & Root Cause Analysis

### Baseline (`Before`) — Protection Working as Designed
- All 50 k6 VUs shared a single Docker bridge IP against the production Nginx rate limit (`10r/s`), so **4,339** `POST /api/generate` requests were rejected with `429 Too Many Requests` before reaching the queue.
- Of the requests that passed the limiter, the single demo account (`alice@demo.local`) exhausted its credits (**580** `402` responses), capping actual enqueued jobs at **9** and keeping peak queue depth at **8**.
- Because rejections returned in milliseconds, overall HTTP p95 looked low (**34.84 ms**) and raw req/s looked high (**82.05 req/s**)—a classic lesson that high throughput on error responses does not equal job capacity.

### Changes Made for the `After` Run
1. Added an isolated Docker-only benchmark proxy (`infra/nginx/nginx.loadtest.conf`) so API and queue behavior could be measured **without** weakening the normal rate-limited edge.
2. Seeded **50 synthetic user accounts** (`loadtest/prepare_users.sql`) to eliminate single-account credit exhaustion and `SELECT ... FOR UPDATE` row-lock contention on a single user row.
3. Scaled the `worker` service to **3 replicas** (and removed a Compose `depends_on` link from `k6` to `worker` that otherwise reconciled scaled replicas back down to `1`).

### Remaining Bottleneck in `After` (Honest Engineering Assessment)
- Removing the edge cap and single-account limit succeeded in queueing **380 real jobs with zero `5xx` errors**, but shifted pressure directly to the backend and queue:
  - **API latency (`p95 = 6.86s` overall, `12.38s` on `/api/generate`):** Each request opens a fresh synchronous `psycopg.connect()` connection (no connection pool) inside a 2-worker Uvicorn container capped at `256 MiB` RAM on a shared laptop host. Under 50 concurrent VUs, `api-1` climbed to **160.3 MiB / 256 MiB (62.63%)** memory usage and **30.77% CPU** after the run, while `http_req_waiting` (`avg=1.42s`, `p95=6.86s`) accounted for virtually all of `http_req_duration`.
  - **Queue saturation (peak depth `377`):** With 30–90s simulated jobs, 3 workers can only drain ~2–6 jobs/minute, whereas 50 VUs submitted 380 jobs (~228/min). Backpressure built up immediately in Redis as expected for an async architecture.
- **Next production improvements (not yet implemented):**
  1. Introduce `psycopg_pool` connection pooling in `api/main.py` and increase Uvicorn worker count/memory headroom.
  2. Autoscale RQ workers based on `eduad_queue_depth` and enforce per-account max-inflight-job quotas so one burst cannot starve the queue.
  3. Separate `setup()` / polling requests into distinct k6 metrics to break down the 291 non-2xx responses (`http_req_failed: 24.57%`) cleanly.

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
