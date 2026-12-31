"""Audit and optionally refund FAILED jobs that have a RESERVE but no RELEASE/CAPTURE entry."""

import argparse
import os
from urllib.parse import quote

import psycopg
from psycopg.rows import dict_row


def build_admin_dsn() -> str:
    if os.getenv("ADMIN_DATABASE_URL"):
        return os.environ["ADMIN_DATABASE_URL"]
    user = quote(os.getenv("POSTGRES_USER", "postgres_admin"), safe="")
    pwd = quote(os.environ["POSTGRES_PASSWORD"], safe="")
    host = os.getenv("DB_HOST", "postgres")
    db = quote(os.getenv("POSTGRES_DB", "eduad_studio"), safe="")
    return f"postgresql://{user}:{pwd}@{host}:5432/{db}"


FIND_SQL = """
SELECT j.id AS job_id, j.user_id, j.credit_cost, j.status, j.created_at
FROM jobs j
WHERE j.status = 'FAILED'
  AND EXISTS (
      SELECT 1
      FROM credit_ledger r
      WHERE r.job_id = j.id AND r.entry_type = 'RESERVE'
  )
  AND NOT EXISTS (
      SELECT 1
      FROM credit_ledger l
      WHERE l.job_id = j.id AND l.entry_type IN ('RELEASE', 'CAPTURE')
  )
ORDER BY j.created_at ASC;
"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Find and safely refund FAILED jobs missing a RELEASE/CAPTURE ledger entry."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="Report only (default behavior)")
    group.add_argument("--apply", action="store_true", help="Apply atomic idempotent refunds")
    args = parser.parse_args()

    dsn = build_admin_dsn()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.transaction():
            rows = conn.execute(FIND_SQL).fetchall()
            total_credits = sum(int(r["credit_cost"]) for r in rows)

            print(f"Unrefunded FAILED jobs found: {len(rows)}")
            print(f"Total credits to refund:      {total_credits}")

            for r in rows[:20]:
                print(
                    f"  - job={r['job_id']} user={r['user_id']} "
                    f"cost={r['credit_cost']} created={r['created_at']}"
                )
            if len(rows) > 20:
                print(f"  ... ({len(rows) - 20} more rows omitted)")

            if not args.apply:
                print("\n[DRY-RUN] No database changes were made. Pass --apply to commit refunds.")
                return

            refunded = 0
            refunded_credits = 0
            for r in rows:
                inserted = conn.execute(
                    """
                    INSERT INTO credit_ledger (user_id, job_id, entry_type, amount, note)
                    VALUES (%s, %s, 'RELEASE', %s, 'Reconciled refund for unrefunded FAILED job')
                    ON CONFLICT (job_id, entry_type) WHERE job_id IS NOT NULL DO NOTHING
                    RETURNING id
                    """,
                    (r["user_id"], r["job_id"], r["credit_cost"]),
                ).fetchone()
                if inserted:
                    conn.execute(
                        "UPDATE users SET credit_balance = credit_balance + %s WHERE id = %s",
                        (r["credit_cost"], r["user_id"]),
                    )
                    refunded += 1
                    refunded_credits += int(r["credit_cost"])

            print(f"\n[APPLIED] Refunded {refunded} job(s), totaling {refunded_credits} credits.")


if __name__ == "__main__":
    main()
