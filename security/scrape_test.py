"""Measure Nginx's production edge rate limiting under a controlled burst."""

import concurrent.futures
import json
import os
import time
import urllib.error
import urllib.request
from collections import Counter

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8080")
TOTAL_REQUESTS = int(os.getenv("SCRAPE_REQUESTS", "120"))
CONCURRENCY = int(os.getenv("SCRAPE_CONCURRENCY", "15"))


def login(email, password):
    request = urllib.request.Request(
        f"{BASE_URL}/api/auth/login",
        data=json.dumps({"email": email, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode())["access_token"]


def fetch_jobs(token):
    request = urllib.request.Request(
        f"{BASE_URL}/api/jobs?limit=50",
        headers={"Authorization": f"Bearer {token}", "User-Agent": "EduAd-Controlled-Scraper/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def main():
    if TOTAL_REQUESTS < 1 or CONCURRENCY < 1:
        raise SystemExit("SCRAPE_REQUESTS and SCRAPE_CONCURRENCY must be positive integers")
    token = login("bob@demo.local", "DemoPass123!")
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        statuses = list(pool.map(lambda _: fetch_jobs(token), range(TOTAL_REQUESTS)))
    elapsed = time.perf_counter() - started
    counts = Counter(statuses)
    print(f"Controlled scrape: {TOTAL_REQUESTS} requests in {elapsed:.2f}s ({TOTAL_REQUESTS / elapsed:.1f} req/s)")
    for code, count in sorted(counts.items()):
        print(f"  HTTP {code}: {count}")
    assert counts.get(429, 0) > 0, "Expected Nginx 429 rate-limit responses under burst"
    print("[PASS] Edge rate limiter mitigated the controlled scrape burst.")


if __name__ == "__main__":
    main()
