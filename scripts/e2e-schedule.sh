#!/usr/bin/env bash
# T4-18: monthly scheduling demo in a real browser, against an ISOLATED stack (Compose project
# "flipos-e2e", sim profile: own database and media volumes, no host ports, simulator included).
# INSTAGRAM_PROVIDER_MODE=simulated is set for THIS project's commands only; the development stack and
# its .env stay in disabled mode. Live publishing stays off. Nothing talks to Meta or any non-local host.
#   scripts/e2e-schedule.sh          demo, restart the isolated stack, check persistence, tear it down
#   scripts/e2e-schedule.sh --keep   same, but leave the isolated stack running for inspection
set -euo pipefail
cd "$(dirname "$0")/.."
PW_VERSION=1.66.1
P=flipos-e2e
export INSTAGRAM_PROVIDER_MODE=simulated WEB_PORT=3000 SIM_PORT=8020   # this project only
DC=(docker compose -p "$P" -f compose.yaml -f compose.e2e.yaml --profile sim)
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
if command -v cygpath >/dev/null 2>&1; then WORK=$(cygpath -m "$WORK"); HOSTPWD=$(pwd -W); else HOSTPWD=$(pwd); fi
mkdir -p "$WORK/fixtures" "$WORK/out"

teardown() {
  vols=$("${DC[@]}" config --volumes | sed "s/^/${P}_/")
  for v in $vols; do case "$v" in ${P}_*) ;; *) echo "refusing: unexpected volume $v" >&2; exit 1;; esac; done
  "${DC[@]}" down -v >/dev/null 2>&1
}

echo "== isolated stack: $P (sim profile, no published ports); previous isolated run removed first"
teardown
"${DC[@]}" up -d --build --wait db api media-worker web meta-sim >/dev/null
"${DC[@]}" exec -T api flipos seed-dev
"${DC[@]}" exec -T api flipos check-config | grep -E "database target|media storage|instagram provider|live publishing"

echo "== next-month fixtures (generated in the api image): images + month, broken and changed-ID CSVs"
MSYS_NO_PATHCONV=1 docker run --rm -v "$WORK/fixtures:/out" --entrypoint python \
  "$("${DC[@]}" images -q api | head -1)" -c "import sys, json; sys.path.insert(0,'/app'); from pathlib import Path; from tests.support.month_fixtures import export; print(json.dumps(export(Path('/out'))))"
ls -l "$WORK/fixtures" | tail -n +2

FWD="require('net').createServer(c=>{const u=require('net').connect(8020,'meta-sim');c.pipe(u).pipe(c);u.on('error',()=>c.destroy());c.on('error',()=>u.destroy());}).listen(8020,'127.0.0.1')"
pw() {
  local web; web=$("${DC[@]}" ps -q web)
  MSYS_NO_PATHCONV=1 docker run --rm --network "container:$web" \
    -e LOCAL_USER_EMAIL="$(get LOCAL_USER_EMAIL)" -e LOCAL_USER_PASSWORD="$(get LOCAL_USER_PASSWORD)" \
    -v "$HOSTPWD/apps/web/e2e:/e2e:ro" -v "$WORK/fixtures:/fixtures:ro" -v "$WORK/out:/out" \
    "mcr.microsoft.com/playwright:v${PW_VERSION}-noble" \
    sh -c "cd /tmp && npm init -y >/dev/null && npm i --no-audit --no-fund playwright@${PW_VERSION} >/dev/null 2>&1 \
      && (node -e \"$FWD\" &) && sleep 1 && cp /e2e/schedule-ui.e2e.mjs . && node schedule-ui.e2e.mjs $1"
}

echo "== route availability"
for path in /drafts /schedule /imports /login /api/auth/session /api/clients/00000000-0000-0000-0000-000000000000/schedule; do
  "${DC[@]}" exec -T web node -e "fetch('http://localhost:3000$path',{redirect:'manual'}).then(r=>console.log('GET $path ->',r.status))"
done

echo "== demo"
pw demo
echo "== restart the whole isolated stack"
"${DC[@]}" restart >/dev/null
"${DC[@]}" up -d --wait db api media-worker web meta-sim >/dev/null
echo "== check after restart"
pw check

echo "== no publication requests: every path the simulator was asked for"
paths=$("${DC[@]}" logs meta-sim 2>&1 | grep -oE '"(GET|POST|PUT|DELETE) [^ ?"]+' | sed 's/^"//' | sort | uniq -c || true)
echo "$paths"
if echo "$paths" | grep -qiE "media|publish|container"; then echo "FAIL: a media/publish request reached the simulator" >&2; exit 1; fi
echo "no media/publish request reached the simulator"

echo "== logs: no credentials or upload capabilities in web, api, media-worker or meta-sim lines"
leaks=$("${DC[@]}" logs web api media-worker meta-sim 2>&1 \
  | grep -E "media/uploads/[^ ]*(sig=|X-Upload-Signature)|X-Amz-Signature=[^[]|access_token=[A-Za-z0-9]|client_secret=[A-Za-z0-9]|[?&]code=[A-Za-z0-9_-]{8}" || true)
[ -z "$leaks" ] || { echo "FAIL: secret-like value in logs:" >&2; echo "$leaks" | sed -E 's/(sig=|Signature=|token=|secret=|code=)[^ &]+/\1<hidden>/g' >&2; exit 1; }
echo "no credential or capability found in logs"

cat "$WORK/out/schedule-demo.json" | grep -E '"(month|days|first_preview|first_run|retry_run|changed_variant|first_receipt)"' || true

if [ "${1:-}" != "--keep" ]; then
  echo "== tear down the isolated stack (project $P only)"
  teardown
fi
echo "E2E SCHEDULE PASS"
