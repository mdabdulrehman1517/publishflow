#!/usr/bin/env bash
# T5-19: background dispatch demo on REAL services (PostgreSQL, Redis, Celery worker, sweeper, relay,
# watchdog) in an ISOLATED Compose project ("flipos-e2e-dispatch": own database, media volume and Redis,
# no host ports). For THIS project only: INSTAGRAM_PROVIDER_MODE=simulated, DISPATCH_ENABLED=true and a
# random one-run REDIS_PASSWORD. The development stack and .env are not touched. Live publishing stays
# off; preparation is a local simulation; nothing talks to Meta or any non-local host.
#
# Faults injected: the worker is SIGKILLed before the posts are due, the relay hands the PREPARE messages
# to Redis with no consumer, Redis is restarted without persistence (the messages are lost), then the
# worker comes back. No browser is open at any point. The watchdog must re-arm the lost messages and every
# post must be prepared once and handed off once at or after its due time: AWAITING_PUBLISHER, never
# "published".
#   scripts/e2e-dispatch.sh          run, check, tear the isolated project down
#   scripts/e2e-dispatch.sh --keep   same, but leave the isolated project running for inspection
set -euo pipefail
cd "$(dirname "$0")/.."
P=flipos-e2e-dispatch
REDIS_PASSWORD=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
export INSTAGRAM_PROVIDER_MODE=simulated DISPATCH_ENABLED=true REDIS_PASSWORD WEB_PORT=3000 SIM_PORT=8020
DC=(docker compose -p "$P" -f compose.yaml -f compose.e2e.yaml --profile sim --profile dispatch)
SERVICES=(db api media-worker web meta-sim redis dispatch-sweeper dispatch-relay dispatch-watchdog dispatch-worker)

teardown() {
  vols=$("${DC[@]}" config --volumes | sed "s/^/${P}_/")
  for v in $vols; do case "$v" in ${P}_*) ;; *) echo "refusing: unexpected volume $v" >&2; exit 1;; esac; done
  "${DC[@]}" down -v >/dev/null 2>&1
}
demo() { "${DC[@]}" exec -T api python devtools/dispatch_demo.py "$@"; }
rkeys() { "${DC[@]}" exec -T redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 --scan' | tr -d '\r'; }

echo "== isolated project: $P (sim + dispatch profiles, no published ports); previous isolated run removed first"
teardown
"${DC[@]}" up -d --build --wait "${SERVICES[@]}" >/dev/null
"${DC[@]}" exec -T api flipos seed-dev >/dev/null
"${DC[@]}" exec -T api flipos check-config | grep -E "database target|instagram provider|live publishing|dispatch"
"${DC[@]}" exec -T dispatch-worker flipos check-config | grep -E "instagram provider|live publishing|dispatch"

echo "== setup over HTTP: connect the simulated account, upload a JPEG, schedule 3 posts (client acme-coffee-demo)"
demo setup --posts 3 --lead 300

echo "== fault 1: SIGKILL the worker (no consumer from here on)"
"${DC[@]}" kill -s SIGKILL dispatch-worker >/dev/null
echo "== wait until the sweeper queued the posts and the relay handed the PREPARE messages to Redis"
demo sent --timeout 420
echo "Redis keys now (names only):"; rkeys | sed 's/^/  /'
bad=$(rkeys | grep -vE '^flipos:dispatch:' || true)
[ -z "$bad" ] || { echo "FAIL: Redis key outside the flipos:dispatch: prefix: $bad" >&2; exit 1; }

echo "== fault 2: restart Redis (no persistence): the queued messages are lost"
"${DC[@]}" restart redis >/dev/null
"${DC[@]}" up -d --wait redis >/dev/null
n=$(rkeys | wc -l | tr -d ' ')
echo "keys after restart: $n"
[ "$n" = 0 ] || { echo "FAIL: Redis kept data across the restart" >&2; exit 1; }

echo "== recover: start the worker again; the watchdog must re-arm the lost deliveries (no browser open)"
"${DC[@]}" start dispatch-worker >/dev/null
demo wait AWAITING_PUBLISHER --timeout 900
demo report
"${DC[@]}" exec -T api flipos dispatch-status

echo "== no publication requests: every path the simulator was asked for"
paths=$("${DC[@]}" logs meta-sim 2>&1 | grep -oE '"(GET|POST|PUT|DELETE) [^ ?"]+' | sed 's/^"//' | sort | uniq -c || true)
echo "$paths"
if echo "$paths" | grep -qiE "media|publish|container"; then echo "FAIL: a media/publish request reached the simulator" >&2; exit 1; fi
echo "no media/publish request reached the simulator"

echo "== logs: no Redis password, broker URL credentials or other secrets in any service's lines"
logs=$("${DC[@]}" logs 2>&1)
if printf '%s' "$logs" | grep -qF "$REDIS_PASSWORD"; then echo "FAIL: the Redis password appears in the logs" >&2; exit 1; fi
leaks=$(printf '%s' "$logs" | grep -E "redis://[^ ]*:[^@ <*\[]+@|access_token=[A-Za-z0-9]|client_secret=[A-Za-z0-9]|[?&]code=[A-Za-z0-9_-]{8}|simtok_|simpage_" || true)
[ -z "$leaks" ] || { echo "FAIL: secret-like value in logs:" >&2; echo "$leaks" | sed -E 's/(:\/\/[^@]*@|token=|secret=|code=|simtok_|simpage_)[^ &]+/\1<hidden>/g' >&2; exit 1; }
echo "no credential found in $(printf '%s\n' "$logs" | wc -l | tr -d ' ') log lines"

if [ "${1:-}" != "--keep" ]; then
  echo "== tear down the isolated project (project $P only)"
  teardown
fi
echo "E2E DISPATCH PASS"
