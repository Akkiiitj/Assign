"""Private RQ task implementation; prompt templates never leave the worker."""

import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import psycopg
from psycopg.rows import dict_row

DB_NAME = os.environ["POSTGRES_DB"]
DB_USER = os.environ["APP_DB_USER"]
DB_PASSWORD = os.environ["APP_DB_PASSWORD"]
DATABASE_URL = (
    f"postgresql://{quote(DB_USER, safe='')}:{quote(DB_PASSWORD, safe='')}"
    f"@{os.getenv('DB_HOST', 'postgres')}:5432/{quote(DB_NAME, safe='')}"
)
ARTIFACTS_DIR = Path(os.getenv("ARTIFACTS_DIR", "/var/lib/eduad/artifacts"))
GEN_MIN_SECONDS = int(os.getenv("GEN_MIN_SECONDS", "30"))
GEN_MAX_SECONDS = int(os.getenv("GEN_MAX_SECONDS", "90"))
JOB_LEASE_TTL_SECONDS = int(os.getenv("JOB_LEASE_TTL_SECONDS", "180"))

PROPRIETARY_PROMPT_TEMPLATES = {
    "product-hero": "[INTERNAL_v3] 3-point rim lighting macro sweep for {product}; 24fps pacing; CTA end-card.",
    "minimal-clean": "[INTERNAL_v3] Soft matte studio backdrop for {product}; subtle kinetic type.",
    "bold-sale": "[INTERNAL_v3] High-contrast split-screen reveal for {product}; urgent hook in first 1.5s.",
    "educator-explainer": "[INTERNAL_v3] Split visual demonstration + concise step callouts for {product}.",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "service": "worker",
            "msg": record.getMessage(),
        }
        for key in ("request_id", "job_id", "user_id", "attempt", "duration_s", "event"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
log = logging.getLogger("eduad.worker")
log.setLevel(logging.INFO)
log.handlers = [handler]
log.propagate = False


def process_video_job(job_id: str, user_id: str, request_id: str):
    started = time.perf_counter()
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('app.current_user_id', %s, true)", (user_id,))
            conn.execute("SELECT set_config('app.current_role', 'user', true)")
            job = conn.execute(
                """UPDATE jobs
                   SET status = 'RUNNING', attempts = attempts + 1,
                       lease_expires_at = %s, updated_at = now()
                   WHERE id = %s AND user_id = %s AND status IN ('QUEUED', 'RUNNING')
                   RETURNING id, product_name, style_preset, credit_cost, attempts, max_attempts""",
                (datetime.now(timezone.utc) + timedelta(seconds=JOB_LEASE_TTL_SECONDS), job_id, user_id),
            ).fetchone()
        if not job:
            log.info("job_skipped", extra={"request_id": request_id, "job_id": job_id, "user_id": user_id})
            return

        try:
            # The current renderer is synthetic; this delay models the generation task.
            sleep_s = random.randint(GEN_MIN_SECONDS, max(GEN_MIN_SECONDS, GEN_MAX_SECONDS))
            time.sleep(sleep_s)
            prompt = PROPRIETARY_PROMPT_TEMPLATES[job["style_preset"]].format(product=job["product_name"])
            ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
            rel_name = f"{job_id}.json"
            artifact_file = ARTIFACTS_DIR / rel_name
            temp_file = ARTIFACTS_DIR / f".{job_id}.tmp"
            # Prompt is used within the worker boundary and is intentionally not persisted/exposed.
            artifact_file_payload = {
                "job_id": job_id,
                "product_name": job["product_name"],
                "style_preset": job["style_preset"],
                "render_seconds": sleep_s,
                "status": "synthetic_artifact_ready",
            }
            _ = prompt
            temp_file.write_text(json.dumps(artifact_file_payload), encoding="utf-8")
            temp_file.replace(artifact_file)

            with conn.transaction():
                conn.execute("SELECT set_config('app.current_user_id', %s, true)", (user_id,))
                conn.execute("SELECT set_config('app.current_role', 'user', true)")
                updated = conn.execute(
                    """UPDATE jobs SET status = 'SUCCEEDED', artifact_path = %s, updated_at = now()
                       WHERE id = %s AND user_id = %s AND status = 'RUNNING' RETURNING id""",
                    (rel_name, job_id, user_id),
                ).fetchone()
                if updated:
                    conn.execute(
                        """INSERT INTO credit_ledger (user_id, job_id, entry_type, amount, note)
                           VALUES (%s, %s, 'CAPTURE', 0, 'Job succeeded; reservation finalized')
                           ON CONFLICT (job_id, entry_type) WHERE job_id IS NOT NULL DO NOTHING""",
                        (user_id, job_id),
                    )
            log.info("job_succeeded", extra={
                "request_id": request_id, "job_id": job_id, "user_id": user_id,
                "attempt": job["attempts"], "duration_s": round(time.perf_counter() - started, 2),
            })
        except Exception as exc:
            with conn.transaction():
                conn.execute("SELECT set_config('app.current_user_id', %s, true)", (user_id,))
                conn.execute("SELECT set_config('app.current_role', 'user', true)")
                current = conn.execute(
                    "SELECT credit_cost, attempts, max_attempts, status FROM jobs WHERE id = %s AND user_id = %s FOR UPDATE",
                    (job_id, user_id),
                ).fetchone()
                if current and current["status"] == "RUNNING" and current["attempts"] >= current["max_attempts"]:
                    conn.execute(
                        "UPDATE jobs SET status = 'FAILED', error_message = %s, updated_at = now() WHERE id = %s",
                        (str(exc)[:200], job_id),
                    )
                    released = conn.execute(
                        """INSERT INTO credit_ledger (user_id, job_id, entry_type, amount, note)
                           VALUES (%s, %s, 'RELEASE', %s, 'Auto-released after max retries')
                           ON CONFLICT (job_id, entry_type) WHERE job_id IS NOT NULL DO NOTHING
                           RETURNING id""",
                        (user_id, job_id, current["credit_cost"]),
                    ).fetchone()
                    if released:
                        conn.execute(
                            "UPDATE users SET credit_balance = credit_balance + %s WHERE id = %s",
                            (current["credit_cost"], user_id),
                        )
            log.error("job_attempt_failed", extra={
                "request_id": request_id, "job_id": job_id, "user_id": user_id,
                "attempt": job["attempts"], "event": str(exc)[:200],
            })
            raise
