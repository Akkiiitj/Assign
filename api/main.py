"""EduAd Studio API: authentication, tenant-scoped jobs, and credit accounting."""

import hashlib
import hmac
import json
import logging
import os
import sys
import time
import uuid
import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import bcrypt
import jwt
import redis
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest, multiprocess
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field
from rq import Queue, Retry

DB_NAME = os.environ["POSTGRES_DB"]
DB_USER = os.environ["APP_DB_USER"]
DB_PASSWORD = os.environ["APP_DB_PASSWORD"]
DATABASE_URL = (
    f"postgresql://{quote(DB_USER, safe='')}:{quote(DB_PASSWORD, safe='')}"
    f"@{os.getenv('DB_HOST', 'postgres')}:5432/{quote(DB_NAME, safe='')}"
)
REDIS_PASSWORD = quote(os.environ["REDIS_PASSWORD"], safe="")
REDIS_URL = f"redis://:{REDIS_PASSWORD}@{os.getenv('REDIS_HOST', 'redis')}:6379/0"
JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "60"))
SIGNED_URL_SECRET = os.environ["SIGNED_URL_SECRET"]
ARTIFACTS_DIR = Path(os.getenv("ARTIFACTS_DIR", "/var/lib/eduad/artifacts"))
GENERATION_CREDIT_COST = int(os.getenv("GENERATION_CREDIT_COST", "10"))
JOB_LEASE_TTL_SECONDS = int(os.getenv("JOB_LEASE_TTL_SECONDS", "180"))
JOB_MAX_RETRIES = int(os.getenv("JOB_MAX_RETRIES", "2"))
STYLE_PRESETS = {"product-hero", "minimal-clean", "bold-sale", "educator-explainer"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "service": "api",
            "msg": record.getMessage(),
        }
        for key in ("request_id", "job_id", "user_id", "method", "path", "status", "latency_ms", "event"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
log = logging.getLogger("eduad.api")
log.setLevel(logging.INFO)
log.handlers = [handler]
log.propagate = False

HTTP_REQUESTS = Counter("eduad_http_requests_total", "HTTP requests", ["method", "path", "status"])
HTTP_LATENCY = Histogram("eduad_http_request_duration_seconds", "HTTP latency", ["method", "path"])
AUTH_FAILURES = Counter("eduad_auth_failures_total", "Failed authentication or authorization", ["reason"])
JOBS_CREATED = Counter("eduad_jobs_created_total", "Jobs created", ["outcome"])
QUEUE_DEPTH = Gauge("eduad_queue_depth", "Current jobs waiting in Redis queue",multiprocess_mode="livemostrecent")

rds = redis.from_url(REDIS_URL, socket_connect_timeout=3, socket_timeout=3)
job_queue = Queue("video_jobs", connection=rds)
pool: ConnectionPool | None = None


@contextmanager
def get_tenant_conn(user_id: str | None = None, role: str | None = None):
    """Borrow a pooled connection and scope all RLS settings to this transaction."""
    assert pool is not None, "Database pool is not open"
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('app.current_user_id', %s, true)", (user_id or "",))
            conn.execute("SELECT set_config('app.current_role', %s, true)", (role or "",))
            yield conn


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    db_pool = ConnectionPool(
        conninfo=DATABASE_URL,
        min_size=4,
        max_size=20,
        timeout=5.0,
        kwargs={"row_factory": dict_row},
        open=False,
    )
    try:
        await asyncio.to_thread(db_pool.open, wait=True, timeout=5.0)
        pool = db_pool
        yield
    finally:
        pool = None
        await asyncio.to_thread(db_pool.close)
        if os.getenv("PROMETHEUS_MULTIPROC_DIR"):
            multiprocess.mark_process_dead(os.getpid())

app = FastAPI(title="EduAd Studio Lite API", docs_url=None, redoc_url=None, lifespan=lifespan)


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = req_id
    start = time.perf_counter()
    response = await call_next(request)
    elapsed = time.perf_counter() - start
    route = request.scope.get("route")
    route_path = route.path if route else request.url.path
    if route_path not in ("/metrics", "/health"):
        HTTP_REQUESTS.labels(request.method, route_path, str(response.status_code)).inc()
        HTTP_LATENCY.labels(request.method, route_path).observe(elapsed)
        log.info("http_request", extra={
            "request_id": req_id, "method": request.method, "path": route_path,
            "status": response.status_code, "latency_ms": round(elapsed * 1000, 2),
        })
    response.headers["X-Request-ID"] = req_id
    return response


def create_token(user_id: str, email: str, role: str) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({
        "sub": user_id,
        "email": email,
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=JWT_EXPIRE_MINUTES),
    }, JWT_SECRET, algorithm=JWT_ALGORITHM)


def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        AUTH_FAILURES.labels("missing_token").inc()
        raise HTTPException(status_code=401, detail="Missing bearer token")
    try:
        claims = jwt.decode(authorization[7:].strip(), JWT_SECRET, algorithms=[JWT_ALGORITHM])
        if not isinstance(claims.get("sub"), str) or claims.get("role") not in {"user", "admin"}:
            raise jwt.InvalidTokenError("Invalid claims")
        return claims
    except jwt.PyJWTError as exc:
        AUTH_FAILURES.labels("invalid_token").inc()
        raise HTTPException(status_code=401, detail="Invalid or expired token") from exc


def signed_download_url(job_id: str, user_id: str, ttl_seconds: int = 300) -> str:
    exp = int(time.time()) + ttl_seconds
    message = f"{job_id}:{user_id}:{exp}".encode()
    sig = hmac.new(SIGNED_URL_SECRET.encode(), message, hashlib.sha256).hexdigest()
    return f"/api/jobs/{job_id}/download?uid={user_id}&exp={exp}&sig={sig}"


def verify_download_signature(job_id: str, user_id: str, exp: int, sig: str) -> bool:
    if exp < int(time.time()):
        return False
    message = f"{job_id}:{user_id}:{exp}".encode()
    expected = hmac.new(SIGNED_URL_SECRET.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


class LoginReq(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class GenerateReq(BaseModel):
    product_name: str = Field(min_length=2, max_length=120)
    style_preset: str = Field(default="product-hero", min_length=1, max_length=64)


@app.get("/health")
def health():
    with get_tenant_conn() as conn:
        conn.execute("SELECT 1")
    rds.ping()
    return {"status": "ok"}


@app.get("/metrics")
def metrics():
    try:
        QUEUE_DEPTH.set(len(job_queue))
    except redis.RedisError:
        pass
    if os.getenv("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return Response(content=generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/api/auth/login")
def login(body: LoginReq):
    with get_tenant_conn() as conn:
        row = conn.execute("SELECT * FROM auth_lookup_by_email(%s)", (body.email.strip(),)).fetchone()
    valid = False
    if row:
        try:
            valid = bcrypt.checkpw(body.password.encode(), row["password_hash"].encode())
        except (ValueError, TypeError):
            valid = False
    if not valid:
        AUTH_FAILURES.labels("bad_credentials").inc()
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return {
        "access_token": create_token(str(row["id"]), row["email"], row["role"]),
        "token_type": "bearer", "role": row["role"], "email": row["email"],
    }


@app.get("/api/me")
def me(user: dict = Depends(get_current_user)):
    with get_tenant_conn(user["sub"], user["role"]) as conn:
        row = conn.execute(
            "SELECT id, email, role, credit_balance FROM users WHERE id = %s", (user["sub"],)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    row["id"] = str(row["id"])
    return row


@app.post("/api/generate", status_code=202)
def generate_video(
    body: GenerateReq,
    request: Request,
    user: dict = Depends(get_current_user),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    if body.style_preset not in STYLE_PRESETS:
        raise HTTPException(status_code=400, detail="Unsupported style preset")
    if not idempotency_key or not 8 <= len(idempotency_key) <= 200:
        raise HTTPException(status_code=400, detail="Idempotency-Key (8–200 characters) is required")

    user_id = user["sub"]
    req_id = request.state.request_id
    lease_expires = datetime.now(timezone.utc) + timedelta(seconds=JOB_LEASE_TTL_SECONDS)

    # Lock the user row so simultaneous requests cannot spend the same credits.
    with get_tenant_conn(user_id, user["role"]) as conn:
        conn.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (user_id,))
        existing = conn.execute(
            "SELECT id, status FROM jobs WHERE user_id = %s AND idempotency_key = %s",
            (user_id, idempotency_key),
        ).fetchone()
        if existing:
            JOBS_CREATED.labels("idempotent_replay").inc()
            return {"job_id": str(existing["id"]), "status": existing["status"], "replayed": True}

        balance = conn.execute(
            "SELECT credit_balance FROM users WHERE id = %s", (user_id,)
        ).fetchone()
        if not balance or balance["credit_balance"] < GENERATION_CREDIT_COST:
            JOBS_CREATED.labels("insufficient_credits").inc()
            raise HTTPException(status_code=402, detail="Insufficient credits")

        job = conn.execute(
            """INSERT INTO jobs
               (user_id, idempotency_key, product_name, style_preset, status, credit_cost,
                max_attempts, request_id, lease_expires_at)
               VALUES (%s, %s, %s, %s, 'RESERVED', %s, %s, %s, %s)
               RETURNING id, status""",
            (user_id, idempotency_key, body.product_name.strip(), body.style_preset,
             GENERATION_CREDIT_COST, JOB_MAX_RETRIES + 1, req_id, lease_expires),
        ).fetchone()
        job_id = str(job["id"])
        conn.execute(
            "UPDATE users SET credit_balance = credit_balance - %s WHERE id = %s",
            (GENERATION_CREDIT_COST, user_id),
        )
        conn.execute(
            """INSERT INTO credit_ledger (user_id, job_id, entry_type, amount, note)
               VALUES (%s, %s, 'RESERVE', %s, 'Hold placed on job creation')""",
            (user_id, job_id, -GENERATION_CREDIT_COST),
        )

    try:
        job_queue.enqueue(
            "tasks.process_video_job", job_id, user_id, req_id,
            job_id=job_id, job_timeout=JOB_LEASE_TTL_SECONDS,
            retry=Retry(max=JOB_MAX_RETRIES, interval=0),
        )
        with get_tenant_conn(user_id, user["role"]) as conn:
            conn.execute(
                "UPDATE jobs SET status = 'QUEUED', updated_at = now() WHERE id = %s AND status = 'RESERVED'",
                (job_id,),
            )
    except Exception as exc:
        # Conditional ledger insert makes compensation safe if this path is retried.
        with get_tenant_conn(user_id, user["role"]) as conn:
            inserted = conn.execute(
                """INSERT INTO credit_ledger (user_id, job_id, entry_type, amount, note)
                   VALUES (%s, %s, 'RELEASE', %s, 'Auto-released after enqueue failure')
                   ON CONFLICT (job_id, entry_type) WHERE job_id IS NOT NULL DO NOTHING
                   RETURNING id""",
                (user_id, job_id, GENERATION_CREDIT_COST),
            ).fetchone()
            conn.execute(
                "UPDATE jobs SET status = 'FAILED', error_message = 'Queue enqueue failed', updated_at = now() WHERE id = %s",
                (job_id,),
            )
            if inserted:
                conn.execute(
                    "UPDATE users SET credit_balance = credit_balance + %s WHERE id = %s",
                    (GENERATION_CREDIT_COST, user_id),
                )
        JOBS_CREATED.labels("enqueue_failed").inc()
        log.error("enqueue_failed", extra={"request_id": req_id, "job_id": job_id, "user_id": user_id})
        raise HTTPException(status_code=503, detail="Queue unavailable; credits were released") from exc

    JOBS_CREATED.labels("queued").inc()
    log.info("job_queued", extra={"request_id": req_id, "job_id": job_id, "user_id": user_id})
    return {"job_id": job_id, "status": "QUEUED", "replayed": False}


@app.get("/api/jobs")
def list_jobs(user: dict = Depends(get_current_user), limit: int = Query(default=20, ge=1, le=50)):
    with get_tenant_conn(user["sub"], user["role"]) as conn:
        rows = conn.execute(
            """SELECT id, product_name, style_preset, status, credit_cost, attempts,
                      error_message, request_id, created_at, updated_at
               FROM jobs WHERE user_id = %s ORDER BY created_at DESC LIMIT %s""",
            (user["sub"], limit),
        ).fetchall()
    for row in rows:
        row["id"] = str(row["id"])
        row["download_url"] = signed_download_url(row["id"], user["sub"]) if row["status"] == "SUCCEEDED" else None
    return {"jobs": rows}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: uuid.UUID, user: dict = Depends(get_current_user)):
    with get_tenant_conn(user["sub"], user["role"]) as conn:
        row = conn.execute(
            """SELECT id, product_name, style_preset, status, credit_cost, attempts,
                      max_attempts, error_message, request_id, created_at, updated_at
               FROM jobs WHERE id = %s""", (str(job_id),)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    row["id"] = str(row["id"])
    row["download_url"] = signed_download_url(row["id"], user["sub"]) if row["status"] == "SUCCEEDED" else None
    return row


@app.get("/api/jobs/{job_id}/download")
def download_artifact(
    job_id: uuid.UUID,
    uid: uuid.UUID,
    exp: int = Query(...),
    sig: str = Query(..., min_length=64, max_length=64),
):
    user_id = str(uid)
    if not verify_download_signature(str(job_id), user_id, exp, sig):
        AUTH_FAILURES.labels("invalid_signed_url").inc()
        raise HTTPException(status_code=403, detail="Invalid or expired download signature")
    with get_tenant_conn(user_id, "user") as conn:
        row = conn.execute(
            "SELECT artifact_path, status FROM jobs WHERE id = %s", (str(job_id),)
        ).fetchone()
    if not row or row["status"] != "SUCCEEDED" or not row["artifact_path"]:
        raise HTTPException(status_code=404, detail="Artifact not available")
    artifact_root = ARTIFACTS_DIR.resolve()
    target = (artifact_root / row["artifact_path"]).resolve()
    if target.parent != artifact_root or not target.is_file():
        raise HTTPException(status_code=404, detail="Artifact missing")
    return FileResponse(target, media_type="application/json", filename=f"eduad-{job_id}.json")


@app.get("/api/credits/ledger")
def credit_ledger(user: dict = Depends(get_current_user), limit: int = Query(default=30, ge=1, le=100)):
    with get_tenant_conn(user["sub"], user["role"]) as conn:
        rows = conn.execute(
            """SELECT id, job_id, entry_type, amount, note, created_at
               FROM credit_ledger WHERE user_id = %s ORDER BY created_at DESC LIMIT %s""",
            (user["sub"], limit),
        ).fetchall()
    for row in rows:
        row["id"] = str(row["id"])
        if row["job_id"]:
            row["job_id"] = str(row["job_id"])
    return {"entries": rows}


@app.get("/api/admin/jobs")
def admin_all_jobs(user: dict = Depends(get_current_user), limit: int = Query(default=50, ge=1, le=100)):
    if user["role"] != "admin":
        AUTH_FAILURES.labels("non_admin_access").inc()
        raise HTTPException(status_code=403, detail="Admin role required")
    with get_tenant_conn(user["sub"], "admin") as conn:
        rows = conn.execute(
            "SELECT id, user_id, status, credit_cost, attempts, created_at FROM jobs ORDER BY created_at DESC LIMIT %s",
            (limit,),
        ).fetchall()
    for row in rows:
        row["id"] = str(row["id"])
        row["user_id"] = str(row["user_id"])
    return {"jobs": rows}
