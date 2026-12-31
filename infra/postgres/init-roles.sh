#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 \
    -v app_db_user="$APP_DB_USER" \
    -v app_db_password="$APP_DB_PASSWORD" \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
    :'app_db_user', :'app_db_password'
) \gexec

GRANT USAGE ON SCHEMA public TO :"app_db_user";
GRANT SELECT, INSERT, UPDATE ON users TO :"app_db_user";
GRANT SELECT, INSERT, UPDATE ON jobs TO :"app_db_user";
GRANT SELECT, INSERT ON credit_ledger TO :"app_db_user";
REVOKE UPDATE, DELETE, TRUNCATE ON credit_ledger FROM :"app_db_user";
REVOKE ALL ON FUNCTION auth_lookup_by_email(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_lookup_by_email(TEXT) TO :"app_db_user";

-- Synthetic local demo accounts (passwords are documented in the local setup notes).
INSERT INTO users (id, email, password_hash, role, credit_balance) VALUES
    ('11111111-1111-1111-1111-111111111111', 'alice@demo.local', crypt('DemoPass123!', gen_salt('bf')), 'user', 100),
    ('22222222-2222-2222-2222-222222222222', 'bob@demo.local', crypt('DemoPass123!', gen_salt('bf')), 'user', 100),
    ('99999999-9999-9999-9999-999999999999', 'admin@demo.local', crypt('DemoAdmin123!', gen_salt('bf')), 'admin', 0)
ON CONFLICT (email) DO NOTHING;

INSERT INTO credit_ledger (user_id, entry_type, amount, note)
SELECT seeded.id, 'GRANT', 100, 'Synthetic seed credits'
FROM users AS seeded
WHERE seeded.email IN ('alice@demo.local', 'bob@demo.local')
  AND NOT EXISTS (
      SELECT 1 FROM credit_ledger AS existing
      WHERE existing.user_id = seeded.id AND existing.job_id IS NULL AND existing.entry_type = 'GRANT'
  );
EOSQL
