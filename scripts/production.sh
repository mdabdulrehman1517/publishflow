#!/usr/bin/env bash
# Operate the production stack (compose.production.yaml with .env.production). See docs/instagram/deployment.md.
#   scripts/production.sh check            missing or invalid settings, by name only (nothing is started or sent)
#   scripts/production.sh deploy           build, back up, migrate, start, wait until healthy
#   scripts/production.sh status           container health
#   scripts/production.sh logs [service]
#   scripts/production.sh backup           database dump into backups/
#   scripts/production.sh restore <file>   replace the database with a dump (asks first)
#   scripts/production.sh rollback <tag>   run earlier images again (does not undo migrations)
#   scripts/production.sh flipos <args>    any flipos command, e.g.: flipos r2-check
#   scripts/production.sh stop             stop everything; data is kept
set -euo pipefail
cd "$(dirname "$0")/.."
ENV=.env.production
[ -f "$ENV" ] || { echo "Run first: scripts/bootstrap-env.sh --production <domain>" >&2; exit 1; }
DC=(docker compose --env-file "$ENV" -f compose.production.yaml)
get() { grep -E "^$1=" "$ENV" | tail -1 | cut -d= -f2-; }
check() { "${DC[@]}" build migrate && "${DC[@]}" run --rm --no-deps -T api flipos config-check "$@"; }

backup() {
  mkdir -p backups; umask 077
  local f; f="backups/publishflow-$(date -u +%Y%m%dT%H%M%SZ).dump"
  "${DC[@]}" exec -T db pg_dump -U "$(get POSTGRES_USER)" -d "$(get POSTGRES_DB)" -Fc >"$f.part"
  [ -s "$f.part" ] || { rm -f "$f.part"; echo "backup failed" >&2; exit 1; }
  mv "$f.part" "$f"; echo "backup: $f (copy it off this server; media is in R2)"
}

wait_healthy() {
  "${DC[@]}" up -d
  local bad=starting
  for _ in $(seq 48); do   # up to 4 minutes; migrate has already finished here, so it is not listed
    bad=$("${DC[@]}" ps --format '{{.Service}} {{.State}} {{.Health}}' | awk '$2 != "running" || ($3 != "" && $3 != "healthy")')
    [ -z "$bad" ] && break
    sleep 5
  done
  "${DC[@]}" ps -a
  [ -z "$bad" ] || { printf 'Not healthy:\n%s\nSee: scripts/production.sh logs\n' "$bad" >&2; exit 1; }
}

case "${1:-}" in
  check) shift; check "$@" ;;
  deploy)
    check
    "${DC[@]}" build
    if [ -n "$("${DC[@]}" ps -q --status running db)" ]; then backup; fi
    wait_healthy ;;
  status) "${DC[@]}" ps -a ;;
  logs) shift; "${DC[@]}" logs --tail 200 "$@" ;;
  backup) backup ;;
  restore)
    [ -f "${2:-}" ] || { echo "usage: scripts/production.sh restore <file>" >&2; exit 2; }
    read -r -p "Replace the current database with $2? Type yes: " a; [ "$a" = yes ] || exit 1
    backup
    "${DC[@]}" stop proxy web api media-worker dispatch-sweeper dispatch-relay dispatch-watchdog dispatch-worker
    "${DC[@]}" exec -T db pg_restore -U "$(get POSTGRES_USER)" -d "$(get POSTGRES_DB)" --clean --if-exists \
      --single-transaction --exit-on-error <"$2"
    echo "Restored. The services stay stopped: a restored database may not know about posts published after the backup."
    echo "Compare scheduled posts with Instagram, set LIVE_PUBLISHING_ENABLED=false if unsure, then run: scripts/production.sh deploy" ;;
  rollback)
    [ -n "${2:-}" ] || { echo "usage: scripts/production.sh rollback <tag>" >&2; exit 2; }
    docker image inspect "publishflow-api:$2" "publishflow-web:$2" >/dev/null || exit 1
    # --no-deps: the older image must not run migrations; it refuses to dispatch against an unknown schema
    RELEASE_TAG="$2" "${DC[@]}" up -d --no-deps --no-build web api media-worker dispatch-sweeper dispatch-relay \
      dispatch-watchdog dispatch-worker
    echo "Now set RELEASE_TAG=$2 in $ENV." ;;
  flipos)
    shift; T=(); [ -t 0 ] || T=(-T)
    "${DC[@]}" run --rm --no-deps ${T[@]+"${T[@]}"} api flipos "$@" ;;
  stop) "${DC[@]}" down ;;
  *) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
