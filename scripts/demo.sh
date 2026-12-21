#!/usr/bin/env bash
# Local product demo on an ISOLATED Compose project ("flipos-demo"): own database, media, Redis and
# simulator volumes, own ports. The development stack, its volumes and .env are not touched.
# Publishing goes to the LOCAL simulator only; live publishing stays refused at startup.
#   scripts/demo.sh up        build and start the stack, create the local demo user and clients
#   scripts/demo.sh seed      connect the simulated account, import the demo campaign, publish three posts to
#                             the simulator (safe to repeat: the import is matched on external_id)
#   scripts/demo.sh soon      schedule one more post about seven minutes ahead, to show a publication live
#   scripts/demo.sh pack      write next campaign's CSV and media to demo-content/ for a live bulk import
#   scripts/demo.sh rebuild   rebuild the web app after a code change
#   scripts/demo.sh login     print the local demo sign-in
#   scripts/demo.sh activity  show what the background workers did (read-only, Indian time)
#   scripts/demo.sh watch     the same, refreshed every 3 seconds; Ctrl+C to leave
#   scripts/demo.sh stop      stop the containers (data is kept)
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] || { echo "run scripts/bootstrap-env.sh first" >&2; exit 1; }
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
P=flipos-demo
# Derived, never stored or printed: stable across runs, so `up` does not recreate Redis every time.
REDIS_PASSWORD=$(printf 'flipos-demo-redis:%s' "$(get SESSION_SECRET)" | sha256sum | cut -c1-48)
# The demo never uses the company's credentials, even when .env holds them.
export META_APP_ID= META_APP_SECRET= STORAGE_BACKEND=local LIVE_PUBLISHING_ENABLED=false INSTAGRAM_NATIVE_AUDIO_ENABLED=false
export REDIS_PASSWORD INSTAGRAM_PROVIDER_MODE=simulated DISPATCH_ENABLED=true PUBLISH_SIMULATION_ENABLED=true \
  WEB_PORT="${DEMO_WEB_PORT:-3100}" API_PORT="${DEMO_API_PORT:-8110}" SIM_PORT="${DEMO_SIM_PORT:-8021}" \
  POSTGRES_PORT="${DEMO_POSTGRES_PORT:-5542}"
DC=(docker compose -p "$P" -f compose.yaml -f compose.demo.yaml --profile sim --profile dispatch)
URL="http://localhost:$WEB_PORT"

wait_web() {
  echo "waiting for the web app at $URL"
  for _ in $(seq 1 120); do
    curl -fsS -o /dev/null "$URL/login" 2>/dev/null && { echo "ready: $URL"; return; }
    sleep 2
  done
  "${DC[@]}" logs --tail 40 web >&2
  exit 1
}

activity() {
  "${DC[@]}" exec -T db psql -U flipos -d flipos -q -P footer=off <<'SQL'
SET default_transaction_read_only = on;
SET timezone = 'Asia/Kolkata';
\echo BACKGROUND STEPS (simulator only, newest last)
SELECT * FROM (
  SELECT to_char(a.due_at,'DD Mon HH24:MI:SS') AS planned, to_char(a.first_claimed_at,'HH24:MI:SS') AS started,
         to_char(a.completed_at,'HH24:MI:SS') AS finished, a.step, a.status AS result, a.attempts AS tries,
         coalesce(a.last_error_code,'-') AS error, left(replace(r.composed_text,E'\n',' '),32) AS post
  FROM dispatch_actions a JOIN post_revisions r ON r.post_id=a.post_id AND r.revision_no=a.revision_no
  ORDER BY a.created_at DESC LIMIT 14) x ORDER BY planned, started;
\echo POSTS: PUBLISHED = the simulator confirmed it, PENDING = not sent yet
SELECT status, count(*) AS posts, to_char(min(scheduled_at) FILTER (WHERE status='PENDING'),'DD Mon HH24:MI') AS next_due
  FROM scheduled_posts GROUP BY status ORDER BY status;
SQL
}

case "${1:-}" in
  activity) activity ;;
  watch) while out=$(activity); do clear; date "+now %H:%M:%S"; echo "$out"; sleep 3; done ;;
  up)
    "${DC[@]}" up -d --build
    "${DC[@]}" exec -T api flipos seed-dev
    wait_web ;;
  seed) "${DC[@]}" exec -T api python devtools/campaign_demo.py seed ;;
  soon) "${DC[@]}" exec -T api python devtools/campaign_demo.py soon ;;
  pack)
    mkdir -p demo-content
    MSYS_NO_PATHCONV=1 "${DC[@]}" exec -T api python devtools/campaign_demo.py pack | tar -x -C demo-content
    ls demo-content ;;
  rebuild) "${DC[@]}" restart web; wait_web ;;
  login) echo "$URL"; echo "email:    $(get LOCAL_USER_EMAIL)"; echo "password: $(get LOCAL_USER_PASSWORD)" ;;
  stop) "${DC[@]}" stop ;;
  compose) shift; "${DC[@]}" "$@" ;;
  *) sed -n '2,15p' "$0"; exit 2 ;;
esac
