# Publishing and reconciliation (Prompt 6: simulation only)

Everything here runs against the **local simulator** (`apps/api/devtools/meta_sim`). Nothing contacts
Meta, Instagram, R2 or any non-local host, live publishing stays refused at startup, and the real-shaped
adapter is exercised only under a mocked transport. **Real Meta behaviour, real HTTPS media delivery,
R2/S3 and production readiness are all unverified.** This design does not claim exactly-once remote
publication: see [What can still go wrong](#what-can-still-go-wrong).

Related: [dispatch.md](dispatch.md) (Prompt 5 dispatcher), [media.md](media.md), [decisions.md](decisions.md#prompt-6-decisions-2026-12-20).

## Switches (all default OFF)

| Setting | Default | Effect |
|---|---|---|
| `INSTAGRAM_PROVIDER_MODE` | `disabled` | must be `simulated` (`live` is refused at startup) |
| `DISPATCH_ENABLED` | `false` | Prompt 5 dispatcher |
| `PUBLISH_SIMULATION_ENABLED` | `false` | simulated publishing. With it off, the Prompt 5 flow is unchanged: posts stop at `AWAITING_PUBLISHER` and the simulator sees nothing |
| `MEDIA_INTERNAL_BASE_URL` | `http://api:8000` (Compose) | the one origin the simulator may fetch media from |
| `LIVE_PUBLISHING_ENABLED` | `false` | `true` is refused at startup; there is no force-publish switch |

`Settings.publish_config_problem()` returns the first reason publishing must stay idle (disabled flag,
dispatcher problem, production environment, live flag, wrong provider mode, non-local storage, missing or
malformed internal origin). It is checked by the API, the sweep, the worker at claim and again at the
final gate. **Historical handoffs are never auto-sent:** only a post that reaches `PREPARE`/`HANDOFF`
completion while the flag is on gets a `publish_mode`; older `AWAITING_PUBLISHER` rows stay untouched.

## The protocol

All work is an ordinary Prompt 5 `dispatch_actions` row with an exact **work key**, so the existing outbox,
lease, fence and `delivery_seq` mechanisms apply. There is no second scheduler.

| Step | Work key | What it does |
|---|---|---|
| `CREATE_CONTAINER` | `c{ordinal}.b{build}` | delivery pre-flight (fetch+hash a fresh internal URL), then ONE create request. Ordinal 0 = the parent/single item, 1..n = carousel children in approved order |
| `POLL_CONTAINER` | `c{ordinal}.b{build}.p{n}` | one status read; bounded by `PUBLISH_MAX_POLLS`, then `NEEDS_REVIEW` |
| `PUBLISH` | `p{parentbuild}` | pre-flight reads, then the final-intent protocol below |
| `RECONCILE` | `r{n}` | reads the exact intent container only |

A new container **build** is created only for `CREATE_UNKNOWN` (a create whose answer was lost), `ERROR`,
`EXPIRED` or a closed `CREATING` owner, up to `PUBLISH_MAX_CONTAINER_BUILDS`. Orphans stay visible in the
simulator ledger. A carousel parent is created only when every child's latest build is `FINISHED`.

### Final intent (one committed intent grants one send)

1. **Pre-flight, read-only:** read the parent container (must be `FINISHED`) and a fresh quota
   observation. Nothing irreversible has happened; any failure here is a retry or a visible hold.
2. **Intent transaction:** lock pause gate, post, connection, action, then the destination's quota lock;
   re-check eligibility, lease, parent and quota; insert a `HELD` reservation and a `COMMITTED`
   `publish_intents` row with a random `permit`; move the post to `PUBLISHING` and set
   `publish_barrier_at`. From this commit on, the database trigger refuses every edit, reschedule, cancel,
   retry or recovery path.
3. **Send authority:** `COMMITTED -> SENDING` only if the permit, fence and unexpired lease are still ours
   and no pause applies and the post is still `PUBLISHING`. Otherwise the intent is `WITHHELD` and the post
   `UNKNOWN_PUBLISH` (stage `withheld_unsent`; nothing was sent, so this is provable).
4. **One HTTP request** (`media_publish`), no retry, no idempotency header.
5. **Record, keyed on the intent:** a valid media id -> `CONFIRMED`/`PUBLISHED`; any other answer ->
   `UNCERTAIN`/`UNKNOWN_PUBLISH` with a read budget. The `PUBLISH` action is never re-armed.

**Watchdog (`sender_lost`):** a `PUBLISH` claim whose lease expired after the intent is never redriven.
`COMMITTED` (never sent) -> `ABANDONED`, reservation released, stage `abandoned_unsent`. `SENDING`
(may have been sent) -> `UNCERTAIN`, reservation kept, read budget started.

**Reconciliation is read-only.** `RECONCILE` reads the exact container of the intent: `PUBLISHED` with an
id -> `PUBLISHED` (evidence kind `RECONCILE_READ`); `PUBLISHED` without an id -> `PUBLISHED_ID_PENDING`
(confirmed, id unavailable; later reads may recover it); anything else is inconclusive and the budget
shrinks. When the budget is spent the post stays `UNKNOWN_PUBLISH` ("held, reconcile budget used") until
an administrator asks for more reads.

### Quota

One observation row per (provider environment, account); local reservations (`HELD`/`UNCERTAIN`) are
counted against the provider's own reading under a `pg_advisory_xact_lock`. Available = total - provider
usage - local `HELD`/`UNCERTAIN` in the window - local `CONSUMED` newer than the observation. A stale
(`PUBLISH_QUOTA_MAX_AGE_SECONDS`), missing or malformed reading defers the post with a visible reason
(`quota_unavailable`, `quota_shape_changed`, `quota_stale`, `quota_exhausted`); no quota is ever guessed.
Uncertain reservations are never released blindly. External publishers can still use the quota: the
local lock coordinates this system's workers only.

## States and transitions

| From | To | Event (system unless noted) |
|---|---|---|
| `PREPARED` | `AWAITING_PUBLISHER` | `handoff` at the database due instant |
| `AWAITING_PUBLISHER` | `PUBLISHING` | `start_publishing` (intent committed, barrier set) |
| `PUBLISHING` | `PUBLISHED` | `publish_succeeded` (id in the answer) |
| `PUBLISHING` | `UNKNOWN_PUBLISH` | `publish_unknown` (ambiguous answer, withheld, sender lost) |
| `PUBLISHING` | `PUBLISHED_ID_PENDING` | `publish_confirmed_id_pending` |
| `UNKNOWN_PUBLISH` | `PUBLISHED` / `PUBLISHED_ID_PENDING` | `reconcile_published` / `reconcile_id_pending` (read evidence only) |
| `PUBLISHED_ID_PENDING` | `PUBLISHED` | `id_recovered` |
| `PREPARED`, `AWAITING_PUBLISHER` | `NEEDS_REVIEW` | `provider_needs_review` (provably unsent work exhausted) |
| `AWAITING_PUBLISHER` | `MISSED` / `BLOCKED_AUTH` | past the 10-minute grace / authorization lost, **before** any intent |

Removed in Prompt 6: every client-assertion transition (`reconcile_published`, `reconcile_failed`,
`reconcile_inconclusive` by a user), and every route out of `PUBLISHING`/`UNKNOWN_PUBLISH`/
`PUBLISHED_ID_PENDING` except read-only reconciliation. A user cannot mark anything published or failed.

## API

- Every draft carries a `dispatch` object; for a post authorized to publish it includes `publish_mode`
  (`simulated`), `publish_stage`, `publish_reason`, `containers[]` (ordinal, build, kind, status, polls),
  `intent` (status, timestamps, safe outcome code), `provider_media_id` (opaque, `sim:`-prefixed),
  `published_at`, `publish_confirmed_at`, `reconcile_reads`, `reconcile_budget`, `can_reconcile`.
  Tone `success` is used only for a simulated publication and its label always says "simulation".
- `POST /api/clients/{client}/drafts/{draft}/reconcile` body `{expected_version, note?}`. Requires
  `post.reconcile` (administrator). Valid only for `UNKNOWN_PUBLISH` and `PUBLISHED_ID_PENDING`. Raises the
  read budget and schedules read-only checks; it never publishes, retries or asserts an outcome. Another
  client's id is `404`.
- Any mutation (edit, schedule, reschedule, approve, cancel, unschedule, resolve) on a post with a committed
  intent returns `409 publish_in_flight` with `details.intent_committed_at`.

## Real publishing

The same state machine publishes to real accounts when a server runs with `INSTAGRAM_PROVIDER_MODE=live` and all of the live
switches: see [live-meta.md](live-meta.md). `publish_mode` is then `live`, and a published post also has a `permalink`.

## Simulator (local only)

Routes under `/sim-graph/v27.0/`: `POST /{account}/media`, `GET /{account}/content_publishing_limit`,
`GET /{container}`, `POST /{account}/media_publish`. The simulator streams and hashes the media it fetches
from `SIM_MEDIA_ORIGIN` only (exact scheme/host/port, no redirects, bounded size and time) and keeps a
**durable ledger** (`SIM_STATE_FILE`) with its own counters: requests per operation, publish writes
accepted, publications committed, containers created, media fetches and failures. Tests read these
counters, never the application database, for every remote claim.

Fault and ledger routes exist only when `SIM_ADMIN_CONTROLS=true` (default **false**; the isolated e2e
overlay and tests set it) and the module refuses to load when `APP_ENV=production`:
`GET /sim/admin/publish/ledger`, `POST .../faults {rules}`, `POST .../quota`, `POST .../reset`.
Rules: `{op, mode, nth?, times?, account?}`.

| op | modes |
|---|---|
| create | `outage`, `rate_limit`, `revoked`, `malformed`, `drop_response`, `error_status`, `delay:N`, `expire` |
| status | `outage`, `rate_limit`, `malformed`, `unknown_status`, `expire`, `hide_media_id` |
| publish | `commit_then_drop`, `commit_then_500`, `commit_then_malformed`, `reject`, `rate_limit`, `revoked`, `outage` |
| quota | `outage`, `shape_changed` |

## Operating it

```bash
# isolated demo (own project, DB, Redis, media and ledger volumes, no host ports)
scripts/e2e-publish.sh            # add --keep to leave the isolated project running
# enable on a local dev stack (not done by default):
#   PUBLISH_SIMULATION_ENABLED=true INSTAGRAM_PROVIDER_MODE=simulated DISPATCH_ENABLED=true
#   docker compose --profile sim --profile dispatch up -d
# status / quarantine report
docker compose exec api flipos dispatch-status
```

**A post is `UNKNOWN_PUBLISH`.** Do not retry, reschedule or edit (every route refuses, by design). Read the
label and `publish_stage`. If the read budget is spent, an administrator presses **Check again (read-only)**
or calls the reconcile route; the dispatcher reads the same container again. If the simulator's ledger shows
the publication, the next read confirms it. If no read can ever answer, the post stays held: that is the
safe outcome. There is no force-publish.

**`PUBLISHED_ID_PENDING`.** The provider says the container is published but gave no id. The UI says so and
shows no id; reads continue within the budget and the id is recorded only if a read returns one.

**`withheld_unsent` / `abandoned_unsent`.** The request provably never left; the post is still held
because the barrier cannot be reopened. Create a new draft if the content is still wanted.

## What can still go wrong

- The window between "send authority committed" and the request leaving the process is not observable.
  A worker that dies there leaves a post that may or may not have been published. The system treats that as
  unknown and reads; it cannot recall or deduplicate a real request. **A fresh intent with an unobserved
  send remains uncertain.** There is no guaranteed exactly-once claim.
- A resumed sender whose lease expired *after* it already holds `SENDING` may still send its single
  request; fencing cannot recall a socket write. It records the outcome against the same intent and no
  second permit exists.
- External publishers can consume the account's quota concurrently.
- Real Graph behaviour (rate limits, container expiry, whether a published container reports an id,
  carousel and publish limits whose documentation conflicts) is **unverified**.

## Before any live smoke test (not done; not authorized here)

Company-confirmed Meta login product and Graph version; publishing permissions and an eligible professional
test account; a registered callback; secure token and key provisioning; scoped R2/S3 or an approved media
delivery with verified public HTTPS fetch and expiry; an approved late-post policy; account quota evidence;
and explicit enablement and review of live mode (it is refused at startup today).
