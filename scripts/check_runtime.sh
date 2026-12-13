#!/usr/bin/env bash
# Run only against an isolated, temporary installation on the CI runner.
set -euo pipefail

envoy=$1
root="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
cd "$work"
unset ENVOY_DATABASE_URL ENVOY_REDIS_URL
python3 "$root/scripts/create_test_env.py"
echo 'ENVOY_CAILA_API_KEY=wheel-smoke-test' >> .env
sed 's/^metrics_host = .*/metrics_host = "127.0.0.1"/' "$root/docker/envoy.toml" > envoy.toml
trap '"$envoy" stop all' EXIT

"$envoy" init db
"$envoy" init redis

start() {
  "$envoy" up all --migrate
  for attempt in {1..30}; do
    if curl -fs --max-time 2 http://127.0.0.1:9108/metrics > metrics && grep -q '^envoy_redis_up 1' metrics; then
      return
    fi
    sleep 1
  done
  "$envoy" status all
  echo 'Bot did not report a healthy Redis connection' >&2
  return 1
}

# A stopped and restarted container retains its ID but changes StartedAt.
suffix="$(python3 -c 'import hashlib, os; print(hashlib.sha256(os.getcwdb()).hexdigest()[:16])')"
snapshot() {
  for service in db redis logs; do
    docker ps --filter "label=com.docker.compose.project=envoy-$service-$suffix" --quiet
  done | xargs docker inspect --format '{{.Id}} {{.State.StartedAt}}' | sort
}

start
snapshot > before
test "$(wc -l < before)" -eq 4
"$envoy" stop bot
"$envoy" stop caila
start
snapshot > after
diff -u before after
