#!/usr/bin/env bash
# T1-02 smoke test through the web origin (same path the browser uses).
#   phase "create": sign in, create a caption-only draft, print its id
#   phase "check <id>": sign in again with a fresh cookie jar and confirm the draft is unchanged
# Reads the local password from .env without printing it.
set -euo pipefail
cd "$(dirname "$0")/.."
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
WEB="http://localhost:$(get WEB_PORT)"
EMAIL=$(get LOCAL_USER_EMAIL); PW=$(get LOCAL_USER_PASSWORD)
JAR=$(mktemp); trap 'rm -f "$JAR"' EXIT
login=$(curl -fsS -c "$JAR" -H 'Content-Type: application/json' -H "Origin: $WEB" \
  -d "{\"email\":\"$EMAIL\",\"password\":\"$PW\"}" "$WEB/api/auth/login")
csrf=$(printf '%s' "$login" | sed -E 's/.*"csrf_token":"([^"]+)".*/\1/')
client=$(printf '%s' "$login" | sed -E 's/.*"active_client_id":"([^"]+)".*/\1/')
case "${1:-}" in
  create)
    curl -fsS -b "$JAR" -H 'Content-Type: application/json' -H "Origin: $WEB" -H "X-CSRF-Token: $csrf" \
      -H "Idempotency-Key: smoke-$(date +%s%N)" -d '{"caption":"Restart smoke test caption"}' \
      "$WEB/api/clients/$client/drafts" ;;
  check)
    curl -fsS -b "$JAR" "$WEB/api/clients/$client/drafts/$2" ;;
  *) echo "usage: $0 create | check <draft-id>" >&2; exit 2 ;;
esac
echo
