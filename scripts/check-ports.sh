#!/usr/bin/env bash
# Report (never kill) anything already listening on the ports compose will publish.
set -uo pipefail
cd "$(dirname "$0")/.."
get() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2-; }
WEB=${WEB_PORT:-$(get WEB_PORT)}; API=${API_PORT:-$(get API_PORT)}; PG=${POSTGRES_PORT:-$(get POSTGRES_PORT)}
SIM=${SIM_PORT:-$(get SIM_PORT)}
WEB=${WEB:-3000}; API=${API:-8000}; PG=${PG:-5432}; SIM=${SIM:-8020}

busy() {
  if command -v ss >/dev/null 2>&1; then ss -ltn "sport = :$1" 2>/dev/null | tail -n +2 | grep -q .
  else (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; fi
}
ours() {  # ours SERVICE INTERNAL_PORT HOST_PORT -> true if this compose stack already publishes it
  command -v docker >/dev/null 2>&1 || return 1
  docker compose port "$1" "$2" 2>/dev/null | grep -q ":$3\$"
}
rc=0
for triple in "WEB_PORT:$WEB:web:3000" "API_PORT:$API:api:8000" "POSTGRES_PORT:$PG:db:5432" "SIM_PORT:$SIM:meta-sim:8020"; do
  IFS=: read -r name port svc inner <<<"$triple"
  if ours "$svc" "$inner" "$port"; then
    echo "ours  $name=$port is published by this stack's '$svc' service (already running)."
  elif busy "$port"; then
    echo "BUSY  $name=$port is already in use on this machine."
    echo "      Pick a free port: edit $name in .env (e.g. $name=$((port+1))), then re-run. Nothing was stopped."
    rc=1
  else echo "free  $name=$port"; fi
done
exit $rc
