"""RQ worker and lease reconciler for jobs abandoned by a dead worker."""

import logging
import os
import threading
import time
from urllib.parse import quote

import psycopg
import redis
from psycopg.rows import dict_row
from rq import Worker

DB_NAME = os.environ["POSTGRES_DB"]
DB_USER = os.environ["APP_DB_USER"]
DB_PASSWORD = os.environ["APP_DB_PASSWORD"]
DATABASE_URL = (
    f"postgresql://{quote(DB_USER, safe='')}:{quote(DB_PASSWORD, safe='')}"
    f"@{os.getenv('DB_HOST', 'postgres')}:5432/{quote(DB_NAME, safe='')}"
)
REDIS_PASSWORD = quote(os.environ["REDIS_PASSWORD"], safe="")
REDIS_URL = f"redis://:{REDIS_PASSWORD}@{os.getenv('REDIS_HOST', 'redis')}:6379/0"
RECONCILE_INTERVAL_SECONDS = int(os.getenv("RECONCILE_INTERVAL_SECONDS", "30"))
logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("eduad.reconciler")


def stale_job_reconciler():
    """Release reservations once for jobs whose worker lease expired."""
    while True:
        time.sleep(RECONCILE_INTERVAL_SECONDS)
        try:
            with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
                with conn.transaction():
                    # This is a trusted internal worker connection. RLS context is local
                    # to this transaction and never persists on the connection.
                    conn.execute("SELECT set_config('app.current_role', 'admin', true)")
                    stale = conn.execute(
                        """UPDATE jobs
                           SET status = 'RECONCILED', error_message = 'Lease expired; auto-reconciled',
                               updated_at = now()
                           WHERE status IN ('RESERVED', 'QUEUED', 'RUNNING')
                             AND lease_expires_at < now()
                           RETURNING id, user_id, credit_cost"""
                    ).fetchall()
                    for job in stale:
                        inserted = conn.execute(
                            """INSERT INTO credit_ledger (user_id, job_id, entry_type, amount, note)
                               VALUES (%s, %s, 'RELEASE', %s, 'Auto-reconciled stale lease')
                               ON CONFLICT (job_id, entry_type) WHERE job_id IS NOT NULL DO NOTHING
                               RETURNING id""",
                            (job["user_id"], job["id"], job["credit_cost"]),
                        ).fetchone()
                        if inserted:
                            conn.execute(
                                "UPDATE users SET credit_balance = credit_balance + %s WHERE id = %s",
                                (job["credit_cost"], job["user_id"]),
                            )
                    if stale:
                        log.info("reconciled %s stale jobs", len(stale))
        except Exception:
            log.exception("stale job reconciliation failed")


if __name__ == "__main__":
    threading.Thread(target=stale_job_reconciler, daemon=True, name="stale-job-reconciler").start()
    connection = redis.from_url(REDIS_URL, socket_connect_timeout=3, socket_timeout=5)
    Worker(["video_jobs"], connection=connection).work(with_scheduler=False)
