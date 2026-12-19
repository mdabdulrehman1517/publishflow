#!/usr/bin/env bash
# Prompt 4 regression: the existing draft (T1-09/T1-10) and connection (T2-13) browser flows, run against
# an ISOLATED stack (Compose project "flipos-e2e", sim profile, own volumes, no host ports) instead of the
# development stack, so the development drafts, connection rows and .env are never touched.
#   scripts/e2e-flows.sh   create a draft, connect/disconnect, restart, re-check the draft, tear down
set -euo pipefail
cd "$(dirname "$0")/.."
PW_VERSION=1.66.1
P=flipos-e2e
export INSTAGRAM_PROVIDER_MODE=simulated WEB_PORT=3000 SIM_PORT=8020   # this project only
DC=(docker compose -p "$P" -f compose.yaml -f compose.e2e.yaml --profile sim)
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
if command -v cygpath >/dev/null 2>&1; then HOSTPWD=$(pwd -W); else HOSTPWD=$(pwd); fi

teardown() {
  vols=$("${DC[@]}" config --volumes | sed "s/^/${P}_/")
  for v in $vols; do case "$v" in ${P}_*) ;; *) echo "refusing: unexpected volume $v" >&2; exit 1;; esac; done
  "${DC[@]}" down -v >/dev/null 2>&1
}

FWD="require('net').createServer(c=>{const u=require('net').connect(8020,'meta-sim');c.pipe(u).pipe(c);u.on('error',()=>c.destroy());c.on('error',()=>u.destroy());}).listen(8020,'127.0.0.1')"
pw() {  # pw <script> [args...]
  local web script=$1; shift; web=$("${DC[@]}" ps -q web)
  MSYS_NO_PATHCONV=1 docker run --rm --network "container:$web" \
    -e LOCAL_USER_EMAIL="$(get LOCAL_USER_EMAIL)" -e LOCAL_USER_PASSWORD="$(get LOCAL_USER_PASSWORD)" \
    -v "$HOSTPWD/apps/web/e2e:/e2e:ro" "mcr.microsoft.com/playwright:v${PW_VERSION}-noble" \
    sh -c "cd /tmp && npm init -y >/dev/null && npm i --no-audit --no-fund playwright@${PW_VERSION} >/dev/null 2>&1 \
      && (node -e \"$FWD\" &) && sleep 1 && cp /e2e/$script . && node $script $*"
}

echo "== isolated stack: $P (sim profile, no published ports)"
teardown
"${DC[@]}" up -d --build --wait db api media-worker web meta-sim >/dev/null
"${DC[@]}" exec -T api flipos seed-dev
"${DC[@]}" exec -T api flipos check-config | grep -E "database target|instagram provider"

echo "== drafts flow (create, two-tab conflict)"
out=$(pw draft-ui.e2e.mjs create)
echo "$out"
id=$(echo "$out" | sed -n 's/^DRAFT_ID=//p')
[ -n "$id" ] || { echo "no draft id" >&2; exit 1; }

echo "== connection flow (T2-13)"
pw connect-ui.e2e.mjs

echo "== restart the isolated stack, then re-check the draft"
"${DC[@]}" restart >/dev/null
"${DC[@]}" up -d --wait db api media-worker web meta-sim >/dev/null
pw draft-ui.e2e.mjs check "$id"

echo "== tear down the isolated stack (project $P only)"
teardown
echo "E2E FLOWS PASS"
