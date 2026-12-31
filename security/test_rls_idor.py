"""Exercise tenant isolation, signed URL binding, RBAC, and fail-closed RLS."""

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import quote

import psycopg

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8080")


def req(method, path, token=None, body=None, extra_headers=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read().decode(errors="replace")
            return response.status, json.loads(raw) if raw.startswith("{") else {"raw": raw}
    except urllib.error.HTTPError as error:
        raw = error.read().decode(errors="replace")
        return error.code, json.loads(raw) if raw.startswith("{") else {"raw": raw}


def login(email, password):
    code, data = req("POST", "/api/auth/login", body={"email": email, "password": password})
    assert code == 200, f"Login failed for {email}: {code} {data}"
    return data["access_token"]


def check_unset_rls_context():
    database = (
        f"postgresql://{quote(os.environ['APP_DB_USER'], safe='')}:{quote(os.environ['APP_DB_PASSWORD'], safe='')}"
        f"@{os.getenv('DB_HOST', 'postgres')}:5432/{quote(os.environ['POSTGRES_DB'], safe='')}"
    )
    with psycopg.connect(database) as conn:
        for table in ("users", "jobs", "credit_ledger"):
            count = conn.execute(f"SELECT count(*) FROM public.{table}").fetchone()[0]
            assert count == 0, f"RLS fail-closed failure: {table} returned {count} rows with no context"
    print("[PASS] Native RLS returned zero rows on users/jobs/credit_ledger with context unset")


def main():
    alice = login("alice@demo.local", "DemoPass123!")
    bob = login("bob@demo.local", "DemoPass123!")
    admin = login("admin@demo.local", "DemoAdmin123!")
    alice_id = req("GET", "/api/me", token=alice)[1]["id"]
    bob_id = req("GET", "/api/me", token=bob)[1]["id"]

    idem = f"sec-rls-{uuid.uuid4()}"
    code, created = req(
        "POST", "/api/generate", token=alice,
        body={"product_name": "RLS Test Item", "style_preset": "product-hero"},
        extra_headers={"Idempotency-Key": idem},
    )
    assert code == 202, f"Expected 202 creating Alice job, got {code}: {created}"
    job_id = created["job_id"]
    print(f"[PASS] Alice created job {job_id}")

    code, replay = req(
        "POST", "/api/generate", token=alice,
        body={"product_name": "RLS Test Item", "style_preset": "product-hero"},
        extra_headers={"Idempotency-Key": idem},
    )
    assert code == 202 and replay["job_id"] == job_id and replay.get("replayed") is True
    print("[PASS] Idempotency replay returned the same job without a second reservation")

    code, result = req("GET", f"/api/jobs/{job_id}", token=bob)
    assert code == 404, f"IDOR failure: Bob got {code}: {result}"
    print("[PASS] Bob received 404 for Alice's job ID")

    code, bob_jobs = req("GET", "/api/jobs", token=bob)
    assert code == 200 and all(job["id"] != job_id for job in bob_jobs.get("jobs", []))
    print("[PASS] Alice's job is absent from Bob's tenant-scoped job list")

    expiry = int(time.time()) + 300
    signed_message = f"{job_id}:{alice_id}:{expiry}".encode()
    signature = hmac.new(os.environ["SIGNED_URL_SECRET"].encode(), signed_message, hashlib.sha256).hexdigest()
    path = f"/api/jobs/{job_id}/download?uid={alice_id}&exp={expiry}&sig={signature}"
    code, _ = req("GET", path)
    assert code in (200, 404), f"Alice signature was rejected before artifact readiness: {code}"

    bob_path = f"/api/jobs/{job_id}/download?uid={bob_id}&exp={expiry}&sig={signature}"
    code, result = req("GET", bob_path)
    assert code == 403, f"Signed URL user binding failed: Bob's substituted uid got {code}: {result}"
    tampered = f"/api/jobs/{job_id}/download?uid={alice_id}&exp={expiry}&sig={'0' * 64}"
    code, result = req("GET", tampered)
    assert code == 403, f"Tampered signed URL should return 403, got {code}: {result}"
    print("[PASS] Download HMAC is bound to Alice's user ID; Bob substitution and tampering return 403")

    code, result = req("GET", "/api/admin/jobs", token=alice)
    assert code == 403, f"Expected 403 for non-admin, got {code}: {result}"
    code, admin_jobs = req("GET", "/api/admin/jobs", token=admin)
    assert code == 200 and any(str(job["id"]) == job_id for job in admin_jobs.get("jobs", []))
    print("[PASS] RBAC denied Alice and allowed the admin account")

    check_unset_rls_context()
    print("\nALL RLS/IDOR/RBAC SECURITY CHECKS PASSED.")


if __name__ == "__main__":
    main()
