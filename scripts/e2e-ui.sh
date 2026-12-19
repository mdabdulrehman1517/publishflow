#!/usr/bin/env bash
# Optional browser check. Runs Playwright in a throwaway container that shares the web container's
# network, so the browser origin is http://localhost:3000 (an allowed origin). Downloads ~2 GB once.
#   scripts/e2e-ui.sh create        |   scripts/e2e-ui.sh check <draft-id>
set -euo pipefail
cd "$(dirname "$0")/.."
PW_VERSION=1.66.1
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
WEB_CONTAINER=$(docker compose ps -q web)
[ -n "$WEB_CONTAINER" ] || { echo "web container is not running: docker compose up -d" >&2; exit 1; }
MSYS_NO_PATHCONV=1 docker run --rm --network "container:$WEB_CONTAINER" \
  -e LOCAL_USER_EMAIL="$(get LOCAL_USER_EMAIL)" -e LOCAL_USER_PASSWORD="$(get LOCAL_USER_PASSWORD)" \
  -v "$(pwd)/apps/web/e2e:/e2e:ro" "mcr.microsoft.com/playwright:v${PW_VERSION}-noble" \
  sh -c "cd /tmp && npm init -y >/dev/null && npm i --no-audit --no-fund playwright@${PW_VERSION} >/dev/null 2>&1 && cp /e2e/draft-ui.e2e.mjs . && node draft-ui.e2e.mjs $*"
