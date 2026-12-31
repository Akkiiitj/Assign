-- Create up to 50 isolated synthetic users for the tuned 50-VU run.
-- Run as the PostgreSQL administrator through prepare_users.sh.
WITH inserted_users AS (
    INSERT INTO users (id, email, password_hash, role, credit_balance)
    SELECT
        gen_random_uuid(),
        'loadtest-' || lpad(user_number::text, 2, '0') || '@demo.local',
        crypt('LoadTestPass123!', gen_salt('bf')),
        'user',
        50000
    FROM generate_series(1, 50) AS users_to_create(user_number)
    ON CONFLICT (email) DO NOTHING
    RETURNING id
)
INSERT INTO credit_ledger (user_id, entry_type, amount, note)
SELECT id, 'GRANT', 50000, 'Synthetic k6 load-test credits'
FROM inserted_users;
