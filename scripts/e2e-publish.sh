#!/usr/bin/env bash
# T6-25 / T6-22 / T6-32: simulated publishing demo on REAL services (PostgreSQL, Redis, Celery worker,
# sweeper, relay, watchdog, API, media delivery, the LOCAL simulator with its own durable ledger and the
# web UI) in an ISOLATED Compose project ("flipos-e2e-publish": own database, media volume, simulator
# ledger volume and Redis, no host ports). For THIS project only: INSTAGRAM_PROVIDER_MODE=simulated,
# DISPATCH_ENABLED=true, PUBLISH_SIMULATION_ENABLED=true and a random one-run REDIS_PASSWORD. The
# development stack and .env are not touched. Live publishing stays off. Nothing talks to Meta, R2 or any
# non-local host: the simulator fetches media only from the Compose-internal API origin.
#
# What it does: schedules IMAGE, REELS, STORIES and an ordered mixed CAROUSEL with real uploaded assets;
# with no browser open, the simulator COMMITS the first publication and DROPS the response; the worker is
# SIGKILLed, Redis is restarted without persistence (every message lost) and the worker comes back. The
# system must reconcile the original container by READS and end with exactly one publish POST and one
# committed effect per parent (4 and 4), no child ever published, every label "simulation".
#   scripts/e2e-publish.sh          run, check, restart, check again, tear the isolated project down
#   scripts/e2e-publish.sh --keep   same, but leave the isolated project running for inspection
set -euo pipefail
cd "$(dirname "$0")/.."
PW_VERSION=1.66.1
P=flipos-e2e-publish
REDIS_PASSWORD=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
export INSTAGRAM_PROVIDER_MODE=simulated DISPATCH_ENABLED=true PUBLISH_SIMULATION_ENABLED=true REDIS_PASSWORD \
  WEB_PORT=3000 SIM_PORT=8020
DC=(docker compose -p "$P" -f compose.yaml -f compose.e2e.yaml --profile sim --profile dispatch)
SERVICES=(db api media-worker web meta-sim redis dispatch-sweeper dispatch-relay dispatch-watchdog dispatch-worker)
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
if command -v cygpath >/dev/null 2>&1; then HOSTPWD=$(pwd -W); else HOSTPWD=$(pwd); fi

teardown() {
  vols=$("${DC[@]}" config --volumes | sed "s/^/${P}_/")
  for v in $vols; do case "$v" in ${P}_*) ;; *) echo "refusing: unexpected volume $v" >&2; exit 1;; esac; done
  "${DC[@]}" down -v >/dev/null 2>&1
}
demo() { "${DC[@]}" exec -T api python devtools/publish_demo.py "$@"; }
rkeys() { "${DC[@]}" exec -T redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 --scan' | tr -d '\r'; }
pw() {
  local web; web=$("${DC[@]}" ps -q web)
  MSYS_NO_PATHCONV=1 docker run --rm --network "container:$web" \
    -e LOCAL_USER_EMAIL="$(get LOCAL_USER_EMAIL)" -e LOCAL_USER_PASSWORD="$(get LOCAL_USER_PASSWORD)" \
    -v "$HOSTPWD/apps/web/e2e:/e2e:ro" "mcr.microsoft.com/playwright:v${PW_VERSION}-noble" \
    sh -c "cd /tmp && npm init -y >/dev/null && npm i --no-audit --no-fund playwright@${PW_VERSION} >/dev/null 2>&1 \
      && cp /e2e/publish-ui.e2e.mjs . && node publish-ui.e2e.mjs"
}

echo "== isolated project: $P (sim + dispatch profiles, no published ports); previous isolated run removed first"
teardown
"${DC[@]}" up -d --build --wait "${SERVICES[@]}" >/dev/null
"${DC[@]}" exec -T api flipos seed-dev >/dev/null
"${DC[@]}" exec -T api flipos check-config | grep -E "database target|instagram provider|live publishing|dispatch|publish"
"${DC[@]}" exec -T dispatch-worker flipos check-config | grep -E "instagram provider|live publishing|dispatch|publish"

echo "== setup over HTTP: connect the simulated account, upload real assets, schedule IMAGE, REELS, STORIES, CAROUSEL"
demo setup --lead 300

echo "== fault 1 (simulator): the first publish is COMMITTED, then the connection is dropped"
demo fault commit_then_drop
echo "== fault 2 (worker): after the publish request returns, the worker stalls 25 s before recording it"
"${DC[@]}" exec -T dispatch-worker sh -c 'printf "%s" "{\"rules\":[{\"point\":\"worker.after_send\",\"action\":\"sleep:25\",\"match\":{\"step\":\"PUBLISH\"},\"times\":1}]}" > /tmp/flipos-faults.json'
echo "== wait (no browser open) until the simulator has committed the first publication"
demo wait-commit --timeout 1200

echo "== fault 3: SIGKILL the worker inside that window (the response was lost, nothing recorded)"
"${DC[@]}" kill -s SIGKILL dispatch-worker >/dev/null
echo "== fault 4: restart Redis (no persistence): every queued message is lost"
"${DC[@]}" restart redis >/dev/null
"${DC[@]}" up -d --wait redis >/dev/null
n=$(rkeys | wc -l | tr -d ' ')
[ "$n" = 0 ] || { echo "FAIL: Redis kept data across the restart" >&2; exit 1; }
bad=$(rkeys | grep -vE '^flipos:dispatch:' || true)
[ -z "$bad" ] || { echo "FAIL: Redis key outside the flipos:dispatch: prefix: $bad" >&2; exit 1; }
echo "== recover: the worker returns; reconciliation must finish by READS alone"
"${DC[@]}" up -d --wait dispatch-worker >/dev/null
demo wait PUBLISHED --timeout 1500
demo report

echo "== restart every service: the outcomes and counts must survive"
"${DC[@]}" restart >/dev/null
"${DC[@]}" up -d --wait "${SERVICES[@]}" >/dev/null
sleep 20
demo report

echo "== real browser: simulation labels on /schedule and the inspector"
pw

echo "== simulator request log: only the expected endpoints, publish POSTs counted from the simulator itself"
paths=$("${DC[@]}" logs meta-sim 2>&1 | grep -oE '"(GET|POST|PUT|DELETE) [^ ?"]+' | sed 's/^"//' \
  | sed -E 's#/v27.0/[0-9]+/#/v27.0/<id>/#; s#/v27.0/[0-9]{6,}$#/v27.0/<container>#' | sort | uniq -c || true)
echo "$paths"
if echo "$paths" | grep -qE "graph\.facebook|instagram\.com"; then echo "FAIL: a non-simulator host was contacted" >&2; exit 1; fi

echo "== logs: no Redis password, token, signature, caption or broker credential in any service's lines"
logs=$("${DC[@]}" logs 2>&1)
if printf '%s' "$logs" | grep -qF "$REDIS_PASSWORD"; then echo "FAIL: the Redis password appears in the logs" >&2; exit 1; fi
leaks=$(printf '%s' "$logs" | grep -E "redis://[^ ]*:[^@ <*\[]+@|access_token=[A-Za-z0-9]|client_secret=[A-Za-z0-9]|[?&]code=[A-Za-z0-9_-]{8}|[?&]sig=[A-Za-z0-9_-]{8}|[?&]signature=[A-Za-z0-9_-]{8}|simtok_|simpage_|demo carousel|demo feed image|demo reel" || true)
[ -z "$leaks" ] || { echo "FAIL: secret-like value in logs:" >&2; echo "$leaks" | sed -E 's/(:\/\/[^@]*@|token=|secret=|code=|sig=|signature=|simtok_|simpage_)[^ &]+/\1<hidden>/g' >&2; exit 1; }
echo "no credential, signature or caption found in $(printf '%s\n' "$logs" | wc -l | tr -d ' ') log lines"

if [ "${1:-}" != "--keep" ]; then
  echo "== tear down the isolated project (project $P only)"
  teardown
fi
echo "E2E PUBLISH PASS"
