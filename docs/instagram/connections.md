# Instagram connections (Prompt 2)

How a client gets an Instagram account connected, what is stored, and how the local simulator works.
Everything here is **simulated or disabled**. No code path in this repository talks to Meta, and a
simulated pass says nothing about live readiness.

## Modes

`INSTAGRAM_PROVIDER_MODE` selects the provider. It is read at startup and checked by `settings.py`.

| Mode | Allowed where | What happens |
|---|---|---|
| `disabled` (default) | everywhere | The panel shows **Disabled**. Sign-in, drafts and readiness work as before. Every connect, select, check or disconnect request returns 409 `provider_disabled`. |
| `simulated` | `APP_ENV=development` or `test` only | The `SimulatedFacebookLoginAdapter` talks to the local `meta-sim` service. Startup is refused in production, and also when `META_APP_ID` or `META_APP_SECRET` is set (mixing simulator and live credentials is rejected). |
| `live` | nowhere yet | Startup is refused. The real adapter does not exist; nothing can reach Meta. |

`LIVE_PUBLISHING_ENABLED=true` is still refused at startup, independent of this setting.

### Opt in to the simulator (local only)

```bash
# One-off, without editing .env: the shell variable overrides the .env default for this command.
INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d
```

The browser opens the simulator at `http://localhost:${SIM_PORT:-8020}` (loopback only). The API
reaches it at `http://meta-sim:8020`. The OAuth callback is fixed at
`http://localhost:${WEB_PORT:-3000}/api/instagram/callback`. All three are browser- or
service-reachable origins: the browser is never sent to a Compose service name.

To make the opt-in stick, set `INSTAGRAM_PROVIDER_MODE=simulated` and `COMPOSE_PROFILES=sim` in your
own `.env` (both are commented in `.env.example`). Bootstrap never does this for you.

### Opt out

```bash
docker compose --profile sim stop meta-sim   # stops only the simulator container
docker compose up -d                          # recreates api with the .env default (disabled)
```

Existing simulated connections stay in the database. In disabled mode they show as **Disabled** and
cannot be used. Disconnect them first if you want them gone.

## Demo (simulated)

1. `INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d`
2. Open `http://localhost:3000`, sign in (password: `grep '^LOCAL_USER_PASSWORD=' .env`), and choose
   **Acme Coffee (synthetic)**. The header shows "Simulated Instagram provider".
3. **Instagram** → **Connect simulated account**. The synthetic consent page opens on port 8020.
4. Choose **Avery Agency** and **Allow**. You return to `/settings/instagram` with a clean URL and
   a chooser listing 4 selectable rows (one is ineligible, with its reason). Incomplete results are
   counted, not shown.
5. Select **@acme_roastery_sim** (it was on the provider's second results page) and **Connect
   selected account**. The state becomes **Connected** and the account is labelled "(simulated)".
6. Reload: still connected. Switch the client to **Birch**: nothing is shown and, as an editor
   there, you cannot connect. Switch back to Acme.
7. **Disconnect…** → **Yes, disconnect**. Open **Drafts**: the original caption-only drafts are
   unchanged and unscheduled.

Automated version: `scripts/e2e-connect.sh` (T2-13).

## Simulator contract (`apps/api/devtools/meta_sim/app.py`)

This is a contract between our adapter and our simulator. **It is not Meta's API.** Paths, field
names, scopes (`sim_*`), the refresh grant (`sim_refresh`) and token lifetimes are invented so that
nothing can be mistaken for a verified provider fact. The module refuses to import when
`APP_ENV=production`, and it lives under `devtools/`, outside the `flipos_instagram` package.

| Endpoint | Purpose |
|---|---|
| `GET /dialog/oauth` | Synthetic consent page: choose a person, untick permissions, Allow or Cancel. Requires a registered `redirect_uri`, `state` and an S256 `code_challenge` |
| `POST /dialog/oauth/decide` | Redirects to the callback with a single-use `code`, or with `error=access_denied` |
| `POST /oauth/token` | Code exchange (client secret + PKCE verifier) and `sim_refresh`. Codes are single-use and expire |
| `GET /sim-graph/me/accounts?after=` | Paginated Page list (2 per page) with linked IG accounts |
| `GET /sim-graph/accounts/{id}` | Revalidation of one account at confirm time and on health checks |
| `POST /oauth/revoke` | Best-effort revoke on disconnect |
| `/sim/admin/outage`, `/revoke-person`, `/state`, `/send-event` | Local demo controls: toggle an outage, revoke a person's grants, show counts (never tokens), send a signed deauthorize or data-deletion event |

Synthetic people on the consent page:

| Person | Exercises |
|---|---|
| avery | 6 results over 3 pages: unlinked Page, two Business accounts (the roastery on page two), a Creator without Stories, a duplicate, an incomplete row |
| morgan | A different Business account with **no stated expiry** (reconnect changing account; unknown expiry) |
| pat | Personal account and an unlinked Page (specific ineligibility messages) |
| empty | No Pages shared |
| loop, malformed, slow | Repeating cursor, malformed list, list that never answers (bounded failure, then a fresh attempt) |
| broken | Token exchange fails with a 500 whose body contains a fake secret (`SIMSECRET-…`), used to prove it never leaks |

## Flow and safety properties

- **Start** (`POST /api/clients/{id}/instagram/connect`, admin, CSRF): creates an attempt bound to the
  session, user, client and provider. `state` is 32 random bytes and only its SHA-256 is stored; the
  PKCE verifier is stored encrypted. The return path is a fixed allowlist (`/settings/instagram`).
  A newer start supersedes the session's open attempt for that client.
- **Callback** (`GET /api/instagram/callback`): the state is consumed atomically
  (`UPDATE … WHERE status='PENDING' AND expires_at > now()`) **before** the code exchange, so only one
  concurrent callback can win. Session, user, membership and role are rechecked. The response is a
  303 to `/settings/instagram?result=…&reason=…` with `Referrer-Policy: no-referrer`. The callback
  path is excluded from the Next dev request log, and the API access log redacts `code` and `state`.
- **Discovery**: bounded by `DISCOVERY_MAX_PAGES` (10), `DISCOVERY_DEADLINE_SECONDS` (10), per-request
  `PROVIDER_HTTP_TIMEOUT_SECONDS` (3) and cursor-loop detection. Duplicates are dropped and incomplete
  rows are counted.
- **Chooser**: each selectable row gets an opaque handle, `HMAC(session secret, session id + candidate)`.
  Only its digest is stored; it expires with the selection (`SELECTION_TTL_SECONDS`, 600). Nobody can
  submit an account ID or a provider token. Confirm revalidates the account with the provider, then
  takes a per-client advisory lock, re-reads the attempt, rechecks membership and commits.
- **One live connection per client** (partial unique index). Replacing a different account requires
  `confirm_replace`. A failed replacement leaves the original untouched.
- **Generation guard**: every renewal, health update and disconnect is conditional on the generation
  it read. Disconnect bumps the generation, deletes credentials and invalidates open attempts, so a
  late callback or renewal cannot restore access.
- **Health** is on demand (`POST …/check`, editor or admin; or `flipos connection-health --client
  <slug>`). Temporary failures are retried (`HEALTH_CHECK_ATTEMPTS`, 3) and mark the connection
  **Temporarily unavailable**. Only a confirmed `auth_revoked` marks it **Reconnect required** and
  deletes credentials. No scheduled checks exist yet.
- **Renewal** (`flipos connection-renew --client <slug>`) is serialized by the client lock and guarded
  by generation. Whether the real product even has a refresh operation is unknown; the simulator's
  `sim_refresh` is not evidence that it does.
- **Provider events** (`POST /api/provider-events/simulated`, simulated mode only): HMAC-signed with
  `X-Sim-Signature: t=<unix>,v1=<hex>` over `"<t>." + body`, 300 s skew. Deauthorize disconnects
  every live connection that provider user authorized and deletes its credentials; data deletion does
  the same and also scrubs the stored profile fields (username, Page name) on every row for that
  user. Both keep safe audit rows.
- **Drafts never move.** Connecting, replacing and disconnecting never update `scheduled_posts`.

## What is stored

`instagram_connections` gains provider, environment (`local-seed`, `simulated`, `live`), opaque IDs
(simulated IDs are prefixed `sim:`, enforced by a CHECK), Page, account type, granted scopes,
capabilities, token class, token and data-access expiry (NULL means unknown, never invented),
status, generation and UTC timestamps. A trigger makes identity columns immutable; a reconnect to a
different account creates a new row. Encrypted tokens live in `connection_credentials`. Attempts and
chooser rows live in `oauth_attempts` and `oauth_selection_candidates`; a CHECK guarantees that a
closed attempt holds no secrets. `flipos purge-oauth-attempts` removes expired attempts.

## Token encryption keys

AES-256-GCM (`cryptography`), envelope `v1.<key id>.<nonce>.<ciphertext>`, with associated data
binding each value to its purpose, client and row. Keys come from the environment, never the
database:

```
TOKEN_ENCRYPTION_KEYS=k1:<32 random bytes, base64url>
TOKEN_ENCRYPTION_ACTIVE_KEY=k1
```

`scripts/bootstrap-env.sh` adds these only when missing. A key equal to `SESSION_SECRET`, a short or
malformed key, or an unknown active id is refused. If the key ring is missing or invalid, connection
features fail closed (`token_key_unavailable`); sign-in and drafts still work, and disconnect still
works because it only deletes.

Rotation:

1. Generate a new key: `openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\r\n'`.
2. Put it first and make it active: `TOKEN_ENCRYPTION_KEYS=k2:<new>,k1:<old>`,
   `TOKEN_ENCRYPTION_ACTIVE_KEY=k2`. Then run `docker compose up -d` (recreates api).
3. Re-encrypt: `docker compose exec api flipos rotate-token-keys`. It is all-or-nothing.
4. Only after it reports zero rows left on `k1`, remove `k1` and restart again.

Old records stay readable throughout, because every configured key can decrypt.

## Not verified (needs the app owner)

The Facebook Login adapter for real accounts exists since 2026-12-21: see [live-meta.md](live-meta.md).

A simulated pass does not establish live readiness. Before any live work, the owner must supply
these nonsecret facts: the **login product** (Facebook Login with a Page, or Instagram Login), the
**approved permissions**, the **Graph API version**, whether the **test account** is eligible
(professional type, Page linkage), and the **registered callback URL**.
