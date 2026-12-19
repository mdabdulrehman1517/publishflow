#!/usr/bin/env bash
# T3-17: full media demo in a real browser, against an ISOLATED stack (Compose project "flipos-e2e":
# own database volume, own media volume, no host ports). The development stack, its volumes and its
# drafts are never touched. Synthetic fixtures are generated inside the api container.
#   scripts/e2e-media.sh          run demo, restart the isolated stack, check persistence, tear it down
#   scripts/e2e-media.sh --keep   same, but leave the isolated stack running for inspection
set -euo pipefail
cd "$(dirname "$0")/.."
PW_VERSION=1.66.1
P=flipos-e2e
DC=(docker compose -p "$P" -f compose.yaml -f compose.e2e.yaml)
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
# Docker Desktop on Windows needs Windows-style host paths for bind mounts (Git Bash); WSL/Linux unchanged.
if command -v cygpath >/dev/null 2>&1; then WORK=$(cygpath -m "$WORK"); HOSTPWD=$(pwd -W); else HOSTPWD=$(pwd); fi
mkdir -p "$WORK/fixtures" "$WORK/out"

echo "== capability fixture: web copy must equal the server copy"
cmp apps/api/tests/fixtures/media-capabilities.json apps/web/lib/fixtures/media-capabilities.json

teardown() {
  vols=$("${DC[@]}" config --volumes | sed "s/^/${P}_/")
  for v in $vols; do case "$v" in ${P}_*) ;; *) echo "refusing: unexpected volume $v" >&2; exit 1;; esac; done
  "${DC[@]}" down -v >/dev/null 2>&1
}

echo "== isolated stack: $P (no published ports); previous isolated run removed first"
teardown
"${DC[@]}" up -d --build --wait db api media-worker web >/dev/null
"${DC[@]}" exec -T api flipos seed-dev
"${DC[@]}" exec -T api flipos check-config | grep -E "database target|media storage|instagram provider"

echo "== synthetic fixtures (generated in the api container)"
MSYS_NO_PATHCONV=1 docker run --rm -v "$WORK/fixtures:/out" --entrypoint python \
  "$("${DC[@]}" images -q api | head -1)" -c "import sys; sys.path.insert(0,'/app'); from pathlib import Path; from tests.support.media_fixtures import export; export(Path('/out'))"
ls -l "$WORK/fixtures" | tail -n +2

pw() {
  local web; web=$("${DC[@]}" ps -q web)
  MSYS_NO_PATHCONV=1 docker run --rm --network "container:$web" \
    -e LOCAL_USER_EMAIL="$(get LOCAL_USER_EMAIL)" -e LOCAL_USER_PASSWORD="$(get LOCAL_USER_PASSWORD)" \
    -v "$HOSTPWD/apps/web/e2e:/e2e:ro" -v "$WORK/fixtures:/fixtures:ro" -v "$WORK/out:/out" \
    "mcr.microsoft.com/playwright:v${PW_VERSION}-noble" \
    sh -c "cd /tmp && npm init -y >/dev/null && npm i --no-audit --no-fund playwright@${PW_VERSION} >/dev/null 2>&1 && cp /e2e/media-ui.e2e.mjs . && node media-ui.e2e.mjs $1"
}

echo "== route availability (first failure is recorded, not hidden)"
for path in /drafts /login /api/auth/session /api/media/uploads/00000000-0000-0000-0000-000000000000/content; do
  "${DC[@]}" exec -T web node -e "fetch('http://localhost:3000$path',{redirect:'manual'}).then(r=>console.log('GET $path ->',r.status))"
done

echo "== demo"
pw demo
echo "== restart the whole isolated stack"
"${DC[@]}" restart >/dev/null
"${DC[@]}" up -d --wait db api media-worker web >/dev/null
echo "== check after restart"
pw check

echo "== logs: no upload capability in any web or api log line"
leaks=$("${DC[@]}" logs web api media-worker 2>&1 | grep -E "media/uploads/[^ ]*(sig=|X-Upload-Signature)|X-Amz-Signature=[^[]" || true)
[ -z "$leaks" ] || { echo "FAIL: capability in logs:" >&2; echo "$leaks" | sed -E 's/(sig=|Signature=)[^ &]+/\1<hidden>/g' >&2; exit 1; }
echo "no capability found in logs (web, api, media-worker)"

if [ "${1:-}" != "--keep" ]; then
  echo "== tear down the isolated stack (project $P only)"
  teardown
fi
echo "E2E MEDIA PASS"
