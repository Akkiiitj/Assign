CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------------------------------------------------------------------------
-- 1. SCHEMA
-- ---------------------------------------------------------------------------
CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    credit_balance  INTEGER NOT NULL DEFAULT 0 CHECK (credit_balance >= 0),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE jobs (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    idempotency_key  TEXT NOT NULL,
    product_name     TEXT NOT NULL,
    style_preset     TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'RESERVED'
                     CHECK (status IN ('RESERVED', 'QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'RECONCILED')),
    credit_cost      INTEGER NOT NULL CHECK (credit_cost > 0),
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL DEFAULT 3,
    artifact_path    TEXT,
    error_message    TEXT,
    request_id       TEXT,
    lease_expires_at TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, idempotency_key)
);

CREATE INDEX idx_jobs_user_created ON jobs (user_id, created_at DESC);
CREATE INDEX idx_jobs_stale ON jobs (status, lease_expires_at)
    WHERE status IN ('RESERVED', 'QUEUED', 'RUNNING');

-- Append-only financial ledger: every credit change leaves an immutable row
CREATE TABLE credit_ledger (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    job_id      UUID REFERENCES jobs(id) ON DELETE RESTRICT,
    entry_type  TEXT NOT NULL
                CHECK (entry_type IN ('GRANT', 'RESERVE', 'CAPTURE', 'RELEASE', 'REFUND')),
    -- Signed delta to spendable balance: RESERVE is negative, RELEASE/REFUND/GRANT are positive,
    -- CAPTURE is 0 because spendable balance was already reduced at RESERVE time.
    amount      INTEGER NOT NULL,
    note        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Guarantees a job can never be reserved, captured, or released twice
CREATE UNIQUE INDEX uq_ledger_job_entry
    ON credit_ledger (job_id, entry_type)
    WHERE job_id IS NOT NULL;

CREATE INDEX idx_ledger_user_created ON credit_ledger (user_id, created_at DESC);

-- Prevent accidental edits or deletions even from privileged connections
CREATE OR REPLACE FUNCTION prevent_ledger_mutation()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'credit_ledger is append-only (% denied)', TG_OP;
END;
$$;

CREATE TRIGGER trg_ledger_immutable
    BEFORE UPDATE OR DELETE ON credit_ledger
    FOR EACH ROW EXECUTE FUNCTION prevent_ledger_mutation();

-- ---------------------------------------------------------------------------
-- 2. AUTH HELPER (Narrow SECURITY DEFINER so app_user never scans users table)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION auth_lookup_by_email(p_email TEXT)
RETURNS TABLE (id UUID, email TEXT, password_hash TEXT, role TEXT)
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT u.id, u.email, u.password_hash, u.role
    FROM public.users AS u
    WHERE lower(u.email) = lower(p_email)
    LIMIT 1;
$$;

-- ---------------------------------------------------------------------------
-- 3. ROW-LEVEL SECURITY (RLS)
--    Fail-closed: if app.current_user_id is unset, current_setting(..., true)
--    returns NULL and every tenant-scoped query yields 0 rows.
-- ---------------------------------------------------------------------------
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE users FORCE ROW LEVEL SECURITY;

ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;

ALTER TABLE credit_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE credit_ledger FORCE ROW LEVEL SECURITY;

CREATE POLICY users_self_or_admin ON users
    USING (
        id::text = current_setting('app.current_user_id', true)
        OR current_setting('app.current_role', true) = 'admin'
    );

CREATE POLICY jobs_self_or_admin ON jobs
    USING (
        user_id::text = current_setting('app.current_user_id', true)
        OR current_setting('app.current_role', true) = 'admin'
    )
    WITH CHECK (
        user_id::text = current_setting('app.current_user_id', true)
        OR current_setting('app.current_role', true) = 'admin'
    );

CREATE POLICY ledger_self_or_admin_select ON credit_ledger
    FOR SELECT
    USING (
        user_id::text = current_setting('app.current_user_id', true)
        OR current_setting('app.current_role', true) = 'admin'
    );

CREATE POLICY ledger_self_or_admin_insert ON credit_ledger
    FOR INSERT
    WITH CHECK (
        user_id::text = current_setting('app.current_user_id', true)
        OR current_setting('app.current_role', true) = 'admin'
    );
