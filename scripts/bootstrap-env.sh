#!/usr/bin/env bash
# Create/extend the git-ignored environment file. Safe to repeat: only MISSING keys are added; existing values are
# never changed. Secrets are random and are not printed.
#   scripts/bootstrap-env.sh                                   -> .env (development)
#   scripts/bootstrap-env.sh --production publish.example.com  -> .env.production (compose.production.yaml)
set -euo pipefail
cd "$(dirname "$0")/.."

PROD=""; DOMAIN=""
if [ "${1:-}" = "--production" ]; then
  PROD=1; DOMAIN="${2:-}"
  if ! printf '%s' "$DOMAIN" | grep -Eq '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}$'; then
    echo "usage: scripts/bootstrap-env.sh --production <domain, e.g. publish.example.com>" >&2; exit 2
  fi
fi
ENV_FILE=".env${PROD:+.production}"
umask 077
touch "$ENV_FILE"
# a file that does not end with a newline would swallow the next key
[ -s "$ENV_FILE" ] && [ -n "$(tail -c1 "$ENV_FILE")" ] && echo >>"$ENV_FILE"

rand() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex "$1"
  else head -c "$1" /dev/urandom | od -An -tx1; fi | tr -d ' \r\n'  # Windows openssl ends lines with CRLF
}
key32() {  # 32 random bytes, base64url without padding
  if command -v openssl >/dev/null 2>&1; then openssl rand -base64 32
  else head -c 32 /dev/urandom | base64; fi | tr '+/' '-_' | tr -d '=\r\n'
}
has_key() { grep -Eq "^$1=" "$ENV_FILE"; }
TITLE=""
section() { TITLE="$1"; }   # written only when a key of the section is actually added
add() {  # add KEY VALUE  (only if absent)
  if has_key "$1"; then echo "kept    $1"; return; fi
  if [ -n "$TITLE" ]; then printf '\n# ===== %s =====\n' "$TITLE" >>"$ENV_FILE"; TITLE=""; fi
  printf '%s=%s\n' "$1" "$2" >>"$ENV_FILE"; echo "added   $1"
}

section "APPLICATION"
if [ -n "$PROD" ]; then
  add APP_ENV production
  add PUBLIC_DOMAIN "$DOMAIN"
  add PUBLIC_WEB_ORIGIN "https://$DOMAIN"
  add CORS_ORIGINS "https://$DOMAIN"
  add COOKIE_SECURE true
  add RELEASE_TAG "$(date +%Y-%m-%d)"
else
  add APP_ENV development
  add WEB_PORT 3000
  add API_PORT 8000
  add POSTGRES_PORT 5432
  add LOCAL_USER_EMAIL local.operator@example.test
  add LOCAL_USER_PASSWORD "$(rand 12)"
fi
add SESSION_SECRET "$(rand 32)"

section "DATABASE AND REDIS (private networks only)"
add POSTGRES_USER flipos
add POSTGRES_DB flipos
add POSTGRES_PASSWORD "$(rand 24)"
add REDIS_PASSWORD "$(rand 24)"

section "ENCRYPTION AND SIGNING KEYS (back them up separately from the database)"
# An existing ring (and its active key) is never replaced. Rotate with: flipos rotate-token-keys (see README).
if has_key TOKEN_ENCRYPTION_KEYS; then
  echo "kept    TOKEN_ENCRYPTION_KEYS"
  has_key TOKEN_ENCRYPTION_ACTIVE_KEY && echo "kept    TOKEN_ENCRYPTION_ACTIVE_KEY" \
    || echo "WARNING TOKEN_ENCRYPTION_ACTIVE_KEY is missing: set it to one of the ids in TOKEN_ENCRYPTION_KEYS" >&2
else
  add TOKEN_ENCRYPTION_KEYS "k1:$(key32)"
  add TOKEN_ENCRYPTION_ACTIVE_KEY k1
fi
add MEDIA_SIGNING_KEY "$(rand 32)"

section "CLOUDFLARE R2 (guide: docs/instagram/deployment.md; check with: flipos r2-check)"
add STORAGE_BACKEND "$([ -n "$PROD" ] && echo r2 || echo local)"
add R2_ACCOUNT_ID ""
add R2_BUCKET ""
add R2_ACCESS_KEY_ID ""
add R2_SECRET_ACCESS_KEY ""
add R2_ENDPOINT ""

section "META / INSTAGRAM (guide: docs/instagram/live-meta.md; check with: flipos meta-check)"
# Production starts with "disabled": switch to "live" once META_APP_ID and META_APP_SECRET are filled in.
add INSTAGRAM_PROVIDER_MODE disabled
add META_APP_ID ""
add META_APP_SECRET ""
add META_LOGIN_PRODUCT facebook_login
add META_OAUTH_CALLBACK_URL "$([ -n "$PROD" ] && echo "https://$DOMAIN/api/instagram/callback" || true)"
add PUBLISH_GRAPH_VERSION v27.0
add INSTAGRAM_STORIES_ENABLED false

section "REAL PUBLISHING (off until all of the above is verified)"
add LIVE_PUBLISHING_ENABLED false
add LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS ""
add LIVE_PUBLISHING_AUTHORIZATION ""
add DISPATCH_ENABLED false

section "AUDIO (guide: docs/instagram/audio.md)"
add AUDIO_MAX_BYTES 31457280
add AUDIO_MAX_DURATION_SECONDS 600
add AUDIO_RENDER_TIMEOUT_SECONDS 300
add INSTAGRAM_NATIVE_AUDIO_ENABLED false

if [ -z "$PROD" ]; then
  section "LOCAL SIMULATOR (development only)"
  add SIM_PORT 8020
  add SIM_CLIENT_ID flipos-local-sim
  add SIM_CLIENT_SECRET "$(rand 24)"
fi

chmod 600 "$ENV_FILE" 2>/dev/null || true
echo
echo "Done. $ENV_FILE is git-ignored."
if [ -n "$PROD" ]; then
  echo "Fill in the CLOUDFLARE R2 and META sections, then follow docs/instagram/deployment.md."
else
  echo "To read the local sign-in password yourself:"
  echo "  grep '^LOCAL_USER_PASSWORD=' .env"
fi
