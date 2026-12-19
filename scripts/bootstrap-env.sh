#!/usr/bin/env bash
# Create/extend the git-ignored .env. Safe to repeat: only MISSING keys are appended; existing values
# are never changed. Secrets are random and are not printed.
set -euo pipefail
cd "$(dirname "$0")/.."

ENV_FILE=".env"
umask 077
touch "$ENV_FILE"

rand() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex "$1"
  else head -c "$1" /dev/urandom | od -An -tx1; fi | tr -d ' \r\n'  # Windows openssl ends lines with CRLF
}

has_key() { grep -Eq "^$1=" "$ENV_FILE"; }
add() {  # add KEY VALUE  (only if absent)
  if has_key "$1"; then echo "kept    $1"; else printf '%s=%s\n' "$1" "$2" >>"$ENV_FILE"; echo "added   $1"; fi
}

add WEB_PORT 3000
add API_PORT 8000
add POSTGRES_PORT 5432
add POSTGRES_USER flipos
add POSTGRES_DB flipos
add APP_ENV development
add LIVE_PUBLISHING_ENABLED false
add LOCAL_USER_EMAIL local.operator@example.test
add POSTGRES_PASSWORD "$(rand 24)"
add SESSION_SECRET "$(rand 32)"
add LOCAL_USER_PASSWORD "$(rand 12)"

# Prompt 2: Instagram connection. Disabled by default; the simulator is an explicit local opt-in.
key32() {  # 32 random bytes, base64url without padding
  if command -v openssl >/dev/null 2>&1; then openssl rand -base64 32
  else head -c 32 /dev/urandom | base64; fi | tr '+/' '-_' | tr -d '=\r\n'
}
add INSTAGRAM_PROVIDER_MODE disabled
add SIM_PORT 8020
add SIM_CLIENT_ID flipos-local-sim
add SIM_CLIENT_SECRET "$(rand 24)"
# Token encryption key ring: separate from SESSION_SECRET. Generated only when absent; an existing
# ring (and its active key) is never replaced. Rotate with: flipos rotate-token-keys (see README).
if has_key TOKEN_ENCRYPTION_KEYS; then
  echo "kept    TOKEN_ENCRYPTION_KEYS"
  has_key TOKEN_ENCRYPTION_ACTIVE_KEY && echo "kept    TOKEN_ENCRYPTION_ACTIVE_KEY" \
    || echo "WARNING TOKEN_ENCRYPTION_ACTIVE_KEY is missing: set it to one of the ids in TOKEN_ENCRYPTION_KEYS" >&2
else
  add TOKEN_ENCRYPTION_KEYS "k1:$(key32)"
  add TOKEN_ENCRYPTION_ACTIVE_KEY k1
fi

# Prompt 3: media upload capabilities are HMAC-signed with their own key (never SESSION_SECRET).
# Added only when absent; changing it invalidates outstanding upload links only (15 minutes).
add MEDIA_SIGNING_KEY "$(rand 32)"
add STORAGE_BACKEND local

# Prompt 5: background dispatch. OFF by default; the Redis password is only for the private Compose Redis
# (internal network, no host port). Added only when absent.
add DISPATCH_ENABLED false
add REDIS_PASSWORD "$(rand 24)"

chmod 600 "$ENV_FILE" 2>/dev/null || true
echo
echo "Done. .env is git-ignored. To read the local sign-in password yourself:"
echo "  grep '^LOCAL_USER_PASSWORD=' .env"
