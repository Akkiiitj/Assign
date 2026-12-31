#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8080}"
PROMETHEUS_URL="${PROMETHEUS_URL:-http://127.0.0.1:9090}"
ROUNDS="${ROUNDS:-75}"

if ! [[ "$ROUNDS" =~ ^[0-9]+$ ]] || (( ROUNDS < 65 )); then
  echo "ROUNDS must be an integer of at least 65 to satisfy the one-minute alert window." >&2
  exit 2
fi

echo "Sending invalid-token requests to ${BASE_URL} for about ${ROUNDS} seconds..."
for ((second = 1; second <= ROUNDS; second++)); do
  for ((request = 1; request <= 10; request++)); do
    curl --silent --show-error --output /dev/null \
      --request POST "${BASE_URL}/api/generate" \
      --header "Content-Type: application/json" \
      --header "Authorization: Bearer invalid-demo-token" \
      --data '{"product_name":"Incident Probe","style_preset":"product-hero"}' &
  done
  wait || true
  sleep 0.8
done

echo "Traffic complete. Querying Prometheus alerts; allow the evaluation window to finish..."
sleep 15
curl --fail --silent --show-error "${PROMETHEUS_URL}/api/v1/alerts" | python3 -m json.tool
