#!/usr/bin/env bash
# T2-13 browser check of the simulated Instagram connection. Needs the simulator opted in:
#   INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d
# Playwright runs in a throwaway container sharing the web container's network, so the browser sees
# http://localhost:3000 for the app. A small forwarder inside that container makes the simulator's
# browser-facing origin (http://localhost:${SIM_PORT}) reach the meta-sim service, the same origin the
# API hands out in the consent URL. Nothing here talks to Meta or any non-local host.
set -euo pipefail
cd "$(dirname "$0")/.."
PW_VERSION=1.66.1
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
SIM_PORT="$(get SIM_PORT)"; SIM_PORT="${SIM_PORT:-8020}"
WEB_CONTAINER=$(docker compose ps -q web)
[ -n "$WEB_CONTAINER" ] || { echo "web container is not running: docker compose up -d" >&2; exit 1; }
[ -n "$(docker compose ps -q meta-sim)" ] || {
  echo "meta-sim is not running: INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d" >&2; exit 1; }
FWD="require('net').createServer(c=>{const u=require('net').connect(8020,'meta-sim');c.pipe(u).pipe(c);u.on('error',()=>c.destroy());c.on('error',()=>u.destroy());}).listen(${SIM_PORT},'127.0.0.1')"
MSYS_NO_PATHCONV=1 docker run --rm --network "container:$WEB_CONTAINER" \
  -e LOCAL_USER_EMAIL="$(get LOCAL_USER_EMAIL)" -e LOCAL_USER_PASSWORD="$(get LOCAL_USER_PASSWORD)" \
  -v "$(pwd)/apps/web/e2e:/e2e:ro" "mcr.microsoft.com/playwright:v${PW_VERSION}-noble" \
  sh -c "cd /tmp && npm init -y >/dev/null && npm i --no-audit --no-fund playwright@${PW_VERSION} >/dev/null 2>&1 \
    && (node -e \"$FWD\" &) && sleep 1 && cp /e2e/connect-ui.e2e.mjs . && node connect-ui.e2e.mjs"
