#!/usr/bin/env bash
set -euo pipefail

if ! docker compose ps --status running --services | grep -qx postgres; then
  echo "PostgreSQL must be running. Start the core stack first." >&2
  exit 1
fi

docker compose exec -T postgres sh -c \
  'psql --set ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB"' \
  < "$(dirname "$0")/prepare_users.sql"

echo "Prepared any missing loadtest-01 through loadtest-50 users. Password: LoadTestPass123!"
