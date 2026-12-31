#!/usr/bin/env bash
set -euo pipefail

phase="${1:-}"
if [[ "$phase" != "before" && "$phase" != "after" ]]; then
  echo "Usage: $0 before|after" >&2
  exit 2
fi

if [[ "$phase" == "before" ]]; then
  export LOADTEST_TARGET_URL="http://edge:8080"
  export LOADTEST_EMAIL="alice@demo.local"
  export LOADTEST_PASSWORD="DemoPass123!"
  export LOADTEST_USER_PREFIX=""
  export LOADTEST_USER_COUNT="1"
  docker compose up -d --scale worker=1 postgres redis api worker edge
else
  export LOADTEST_TARGET_URL="http://loadtest-edge:8080"
  export LOADTEST_EMAIL="alice@demo.local"
  export LOADTEST_PASSWORD="LoadTestPass123!"
  export LOADTEST_USER_PREFIX="loadtest-"
  export LOADTEST_USER_COUNT="50"
  docker compose up -d --wait postgres
  ./loadtest/prepare_users.sh
  docker compose up -d postgres redis api edge
  docker compose up -d --scale worker=3 worker
fi

samples="$(mktemp)"
peak_file="loadtest/${phase}_queue_peak.txt"
result_file="loadtest/${phase}_results.txt"

sample_queue() {
  while true; do
    value="$(docker compose exec -T redis sh -c \
      'redis-cli -a "$REDIS_PASSWORD" LLEN rq:queue:video_jobs' 2>/dev/null | tr -d '\r' || true)"
    if [[ "$value" =~ ^[0-9]+$ ]]; then
      printf '%s\n' "$value" >> "$samples"
    fi
    sleep 1
  done
}

sample_queue &
sampler_pid=$!
stop_sampler() {
  kill "$sampler_pid" 2>/dev/null || true
  wait "$sampler_pid" 2>/dev/null || true
}
trap stop_sampler EXIT

if docker compose --profile loadtest run --rm k6 2>&1 | tee "$result_file"; then
  k6_status=0
else
  k6_status=$?
fi

stop_sampler
trap - EXIT
awk 'BEGIN { peak = 0 } $1 ~ /^[0-9]+$/ && $1 > peak { peak = $1 } END { print peak }' "$samples" > "$peak_file"
echo "Peak Redis queue depth: $(cat "$peak_file") (saved to $peak_file)"
rm -f "$samples"
exit "$k6_status"
