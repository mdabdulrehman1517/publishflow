# FlipOS Instagram Scheduler — Planning Decisions (Prompt 0)

Status: planning only. No application code, package manifest, container, provider credential, Meta app, or live publishing path exists. This document is the design baseline for Prompt 1 and later phases.

Checked on: 2026-12-19 (local date). Current-provider facts below are references to official Meta documentation checked on that date; they are not proof that the eventual Meta app is configured or approved.

## Goal and guardrails

The product will let an operator manage multiple synthetic/client workspaces, compose one post from ordered assets (a carousel is one post), schedule it in the client's local timezone, close the browser, and later inspect whether it published, failed, or remains uncertain and why.

- Local development works with no Meta, Cloudflare R2, company, SSO, or cloud credentials.
- Live publishing is disabled by configuration and by the default provider adapter. No real provider call is made by local tests or demos.
- Test doubles live under test/support and are never imported by production provider code.
- A publish request has a durable idempotency key and an explicit `unknown` outcome. A timeout/network failure never automatically creates a second publish attempt. Retry requires provider evidence or an explicit operator action with a new safety review.
- All timestamps are stored in UTC; every client has an IANA timezone used to calculate and display local schedule times. DST transitions are handled by timezone-aware libraries and validation.
- Provider-specific capabilities are behind one versioned contract shared by the API and web UI. Unsupported live features are off, not silently approximated.

## Phases, in order

1. **Plan (P0)** — this document and the progress ledger; no code. Demonstrable: reviewed acceptance cases, known prerequisites, proposed tree and Prompt 1 bootstrap.
2. **Runnable foundation (P1)** — Next.js web, FastAPI API, PostgreSQL/Alembic, Redis/Celery, Docker Compose, synthetic auth/client, text-only draft. Demonstrable: sign in locally, save a text-only draft for a synthetic client, restart services, reopen it.
3. **OAuth (P2)** — disabled-by-default Meta Facebook Login adapter, state/nonce/PKCE-or-provider-required protections, token encryption and connection records, callback tests. Demonstrable: local synthetic OAuth flow; real callback only when owner supplies an approved app and explicitly enables it.
4. **Media (P3)** — local media storage, asset metadata, ordered post membership, validation, private-R2 interface. Demonstrable: upload and reopen a synthetic JPEG and a carousel draft without provider calls.
5. **Scheduling (P4)** — client timezone, DST-safe schedule editor, durable due jobs and audit events. Demonstrable: close browser, restart, and see a due post remain scheduled in the correct local time.
6. **Dispatch (P5)** — Celery lease/visibility timeout, outbox/idempotency state machine, provider-independent retry and unknown handling. Demonstrable: simulated dispatch survives worker restart and never duplicates an uncertain request.
7. **Publishing (P6)** — disabled Meta adapter implementation, container creation/status polling/publish mapping only after capability and feature gates. Demonstrable: simulated JPEG publish with recorded request/response and no real provider call; live publishing remains off.
8. **Dashboard (P7)** — calendar/list, post details, asset order, local time, status, provider IDs/errors, retry/resolve controls. Demonstrable: operator sees published, failed, and unknown simulated outcomes and reasons.
9. **Verification (P8)** — integration/e2e/security/timezone/restart tests, provider contract fixtures, operational runbook, acceptance evidence. Demonstrable: reproducible local verification report; live test only if separately authorized and configured.

## Proposed repository and runtime

```text
.
├─ apps/
│  ├─ web/                         # Next.js App Router, TypeScript, Tailwind
│  │  ├─ app/                      # route groups for auth, clients, posts, dashboard
│  │  ├─ components/
│  │  └─ lib/api-contract.ts       # generated/checked client view of capabilities
│  └─ api/                         # FastAPI service and Python package
│     ├─ pyproject.toml
│     ├─ src/flipos_instagram/
│     │  ├─ api/                   # routers, dependencies, schemas
│     │  ├─ domain/                # post, asset, tenant, connection, publish state
│     │  ├─ providers/meta/        # disabled adapter; no test double here
│     │  ├─ storage/               # local filesystem and R2-compatible interface
│     │  ├─ worker/                # Celery tasks, leases, polling
│     │  └─ settings.py
│     ├─ migrations/               # Alembic
│     └─ tests/
│        ├─ unit/
│        ├─ integration/
│        ├─ contract/
│        └─ support/               # fake clock/provider/storage, synthetic fixtures
├─ packages/
│  └─ api-contract/                # versioned JSON/OpenAPI capability contract
├─ infra/
│  └─ docker-compose.yml           # web, api, worker, postgres, redis, local media
└─ docs/instagram/
   ├─ decisions.md
   └─ progress.md
```

The single backend domain model owns Tenant/Client, UserMembership, SocialConnection, Asset, Post, PostAsset(order), Schedule, PublishAttempt, ProviderEvent, and AuditEvent. The API exposes the shared contract; the web client does not duplicate business rules. Suggested state machine: `draft -> scheduled -> dispatching -> submitting -> processing -> published`, with `failed` and `unknown` terminal/review states. `unknown` blocks automatic resubmission until the provider outcome is reconciled.

Local storage is a mounted private volume. The production storage interface will use private Cloudflare R2 with short-lived signed reads/writes and no public bucket URLs. The API/worker may use a short-lived, provider-compatible media URL only when a future provider contract requires it; URLs are not persisted as public links.

## Authentication, navigation, and tenant mapping

Today’s local foundation should use a synthetic email/password or seeded local user, with an explicit `local-only` issuer. It maps `local_user_id -> memberships -> client_id`; every API query requires a membership check. Seed only fake identities and names.

Later, FlipOS integration can be a boundary adapter: accept a signed, short-lived FlipOS identity assertion or OIDC token, map its stable subject to a local `User`, and map FlipOS organization/client IDs to local `Tenant`/`Client` rows. The application navigation should keep product routes (`/clients`, `/posts`, `/calendar`, `/connections`) independent of the host shell, with a future shell link/back-channel adapter. No FlipOS endpoint, SSO claim, role, or client identifier is assumed now. A local account must remain available for development.

## Versioned capabilities contract

Initial proposed contract identifier: `instagram-capabilities/v1`, served by the API and consumed by the UI. It is data, not a scattered set of constants:

```json
{
  "contract": "instagram-capabilities/v1",
  "provider": "meta-instagram",
  "login_product": "facebook-login",
  "graph_api_version": null,
  "host": null,
  "enabled": false,
  "account_types": [],
  "features": {
    "feed_image": false,
    "feed_video": false,
    "carousel": false,
    "reel": false,
    "story": false,
    "status_polling": false
  },
  "limits": {},
  "evidence": []
}
```

The null version/host and empty limits are intentional until the owner selects a pinned product/version and the app configuration is inspected. No universal assumptions are made for Graph `v21.0`, 50 posts/day, 20 carousel slides, 30 hashtags, or automatic 60-day renewal. UI validation must read this contract and keep an absent or disputed feature disabled.

## Provider decision record

### Verified provider facts (official documentation, not app configuration)

| Fact | Source | Date checked | Owner | Confidence | Fallback |
|---|---|---:|---|---|---|
| Meta documents both Facebook Login and a newer Instagram Login; the Instagram Login changelog says it uses `graph.instagram.com`, no Page requirement, and permissions including `instagram_business_basic` and `instagram_business_content_publishing`. | [Instagram API changelog](https://developers.facebook.com/docs/instagram/platform/instagram-api/changelog/) | 2026-12-19 | Meta | High for the cited changelog | Keep the selected Facebook Login adapter disabled until product choice is confirmed; do not mix flows. |
| Facebook Login is a login and permission-consent product; access tokens are scoped credentials and permissions/features may require App Review/Business Verification. | [Graph API getting started](https://developers.facebook.com/docs/graph-api/get-started), [Insights overview](https://developers.facebook.com/docs/insights/overview) | 2026-12-19 | Meta | High | Local synthetic auth; request the minimum scope after product confirmation. |
| The Facebook-linked Instagram publishing route commonly uses an Instagram professional account associated with a Facebook Page and Page/account permissions; exact current requirements must be confirmed for the pinned product/version. | [IG User reference](https://developers.facebook.com/docs/graph-api/reference/ig-user/), [App Review rejection guidance](https://developers.facebook.com/docs/resp-plat-initiatives/appreview/tutorial/rejection-guide/) | 2026-12-19 | Meta | Medium | Do not enable live publishing; verify account/Page linkage in the Meta app before implementation. |
| The media edge creates a media container and `media_publish` publishes by `creation_id`; official reference shows provider errors for invalid tokens, unsupported media, aspect ratio, caption length and rate limits. | [IG User Media reference](https://developers.facebook.com/docs/graph-api/reference/shadow-ig-user/media/), [IG User Media Publish reference](https://developers.facebook.com/docs/graph-api/reference/shadow-ig-user/media_publish/) | 2026-12-19 | Meta | High for the cited reference pages | Implement a provider state machine with idempotency and explicit unknown; do not retry a submission blindly. |
| Rate limits are documented as dynamic/platform or business-use-case limits and can return error codes; the official reference exposes a content-publishing-limit edge, but it does not validate a universal daily number for this project. | [Graph API rate limits](https://developers.facebook.com/docs/graph-api/overview/rate-limiting) | 2026-12-19 | Meta | High | Treat limits as capabilities evidence and record provider response; throttle locally. |
| Provider error handling includes expired/invalid sessions and duplicate-post errors among other recovery categories. | [Graph API error handling](https://developers.facebook.com/docs/graph-api/guides/error-handling) | 2026-12-19 | Meta | High | Classify errors into retryable, operator-action, and unknown; deduplicate by idempotency key. |

### Company choices (proposed, awaiting owner approval)

| Decision | Proposed choice | Owner | Confidence | Fallback |
|---|---|---|---|---|
| Product | Start with the brief’s Facebook Login assumption, behind a disabled adapter. | App owner | Low until confirmed | Select Instagram Login as a separate adapter; never combine flows. |
| Graph version | Pin a supported current version after owner confirms product and Meta app dashboard. | App owner/engineering | Unknown | Keep `graph_api_version: null`; no live calls. |
| API host | Derive from selected product/version; do not hard-code now. | Engineering after owner decision | Unknown | Disabled adapter. |
| Access | Least privilege; client connection belongs to one tenant and is encrypted at rest. | App owner/security | Proposed | Manual local connection fixture. |
| Storage | Local volume in development; private R2 in live use. | Engineering/ops | Proposed | Keep local-only mode. |
| Publish safety | One durable attempt per idempotency key; uncertain response is `unknown`, requiring reconciliation. | App owner/engineering | High | Stop dispatch and show operator action. |
| Retention | Default local retention 30 days after deletion/archive; live retention requires owner decision. | App owner | Low | Retain until explicit policy is supplied. |

### Test fixtures (not provider facts)

- `tenant_demo`, `client_acme`, `local_operator@example.test`, and fake provider IDs/tokens are synthetic and must never be accepted by a live adapter.
- `jpeg-fixture-01` is a generated or checked-in tiny JPEG used for local simulation; it is not an operator asset.
- Fake provider responses cover success, rejected media, rate limit, expired token, timeout after submit, and duplicate-post error. They live in `apps/api/tests/support`.
- A simulated JPEG publish means a fake provider records exactly one submission and returns a synthetic published ID. It proves state transitions, not Meta compatibility.

## Facebook Login assumption: isolated and incomplete

The brief names “Instagram API with Facebook Login”. That phrase is not enough to select a current Meta product. The plan therefore has exactly one provisional `facebook-login` adapter and keeps it disabled. We will not add an Instagram Login path in parallel or fall back between them at runtime.

The following must be confirmed before live OAuth/publishing: login product, supported pinned Graph version, host, requested scopes, app access level (development/live), eligible Instagram account types, whether Page linkage is required, token type and storage, token lifecycle/refresh behavior, exact redirect URIs, App Review and Business Verification requirements, and a Meta test account. The expected Facebook-linked design may require an Instagram professional account, a linked Facebook Page, a Page-capable person/token, and publishing permission, but those are not approved project facts.

Provider references for later implementation: [Facebook Login overview](https://developers.facebook.com/docs/facebook-login/overview), [Graph API getting started](https://developers.facebook.com/docs/graph-api/get-started), [IG User](https://developers.facebook.com/docs/graph-api/reference/ig-user/), [IG User Media](https://developers.facebook.com/docs/graph-api/reference/shadow-ig-user/media/), [IG User Media Publish](https://developers.facebook.com/docs/graph-api/reference/shadow-ig-user/media_publish/), [rate limits](https://developers.facebook.com/docs/graph-api/overview/rate-limiting), and [error handling](https://developers.facebook.com/docs/graph-api/guides/error-handling). The search/reference pages checked did not provide enough single-version evidence to authorize stories, exact carousel count, all image/video specs, container lifetime, polling intervals, or a universal quota; those remain disabled/unverified until pinned-version pages are reviewed.

## Open company decisions and safe local defaults

The app owner alone must answer: which FlipOS identity/role maps to scheduler access; which clients can be connected; who approves a post; which timezone is authoritative when a client/user differs; acceptable delay; behavior for late posts (publish late, skip, or require approval); retention of assets, captions, tokens, logs and provider responses; upload/storage budget; supported post types; whether stories/reels are in scope; and who may retry or resolve an uncertain result.

Safe local defaults: synthetic local login; UTC storage plus explicit `America/New_York` demo client timezone; no approval gate; late jobs become `due` and require no provider call; 30-day local media retention; 1 GiB local media budget warning; no live credentials; feed JPEG simulation only; no stories/reels; no automatic token renewal; and operator-only resolution of `unknown`.

## Prompt 1 bootstrap (proposed commands, not run)

Preferred Windows 11 path: open Ubuntu in WSL2 from `D:\FlipOS`, ensure Docker Desktop uses the WSL integration, and run from the Linux-mounted project path or a WSL clone of this folder. Equivalent standard Linux shell commands are shown alongside.

```bash
# Windows PowerShell (proposed; not run)
wsl --status
wsl -l -v
docker version
docker compose version
node --version
python3 --version
git --version

# WSL Ubuntu / standard Linux shell (proposed; not run)
cd /mnt/d/FlipOS                 # Linux equivalent: cd /path/to/FlipOS
docker version
docker compose version
node --version
python3 --version
git --version

# Prompt 1 bootstrap (proposed; do not run during P0)
mkdir -p apps/web apps/api/src/flipos_instagram apps/api/tests/support \
  apps/api/migrations packages/api-contract infra docs/instagram
cd apps/api
python3 -m venv .venv
. .venv/bin/activate             # PowerShell equivalent: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
# Add pinned dependencies in Prompt 1 only, then run the test suite.
cd ../..
docker compose -f infra/docker-compose.yml up --build
```

Prompt 1 should first create the manifests and Compose services, then migrate the database, seed only synthetic data, and implement the text-only draft demonstration. Package installation, application initialization, and Compose startup are intentionally not part of Prompt 0.

## Acceptance review for Prompt 0

| Case ID | Scenario | Expected outcome | Status in P0 | Test path |
|---|---|---|---|---|
| T0-01 | No credentials or no confirmed login product | Offline development remains possible; blockers are listed; live publishing stays disabled. | **Pass — reviewed against plan** | `docs/instagram/decisions.md` sections “Goal and guardrails”, “Provider decision record”, “Facebook Login assumption” |
| T0-02 | Empty directory with no `.git`, code or package files | Create only the two planning documents without requesting a repository or generating the application. | **Pass — reviewed against plan** | `docs/instagram/progress.md` actual checks and this document’s repository/tree section |
| T0-03 | Two sources disagree on a media limit | Document both and require pinned-version evidence or keep disputed range disabled. | **Pass — reviewed against plan** | This document’s capabilities contract and provider-reference paragraph; no disputed limit is enabled |
| T0-04 | Task resumes in a new coding tool | Handoff explains Prompt 1 and preserves confirmed decisions. | **Pass — reviewed against plan** | `docs/instagram/progress.md` handoff and “Prompt 1 bootstrap” above |

“Pass” here means the acceptance case was reviewed against the plan only, as required by P0. It is not an application or provider integration test.

## Prompt 1 decisions (2026-12-19)

These decisions supersede the matching parts of the P0 proposal above. The P0 text is kept as history.
Details are in [foundation.md](foundation.md).

| Topic | P0 proposal | Prompt 1 decision | Why |
|---|---|---|---|
| Compose location | `infra/docker-compose.yml` | root `compose.yaml` | the Prompt 1 brief asks for a root compose file; `docker compose` finds it without `-f` |
| Redis / Celery | in the P1 stack | **deferred to P5** (dispatch) | no background work exists yet; the brief says Redis can wait |
| State machine | `draft → scheduled → dispatching → submitting → processing → published`, plus failed/unknown | `DRAFT → AWAITING_APPROVAL → PENDING → QUEUED → PREPARING → READY → PUBLISHING → PUBLISHED`, plus `RETRY_WAIT`, `BLOCKED_AUTH`, `NEEDS_REVIEW`, `FAILED`, `CANCELLED`, `MISSED`, `UNKNOWN_PUBLISH`, in one shared table (`domain/states.py`) | the brief defines it; `UNKNOWN_PUBLISH` exits only through reconciliation, keeping the P0 “unknown blocks resubmission” rule |
| Domain names | Tenant/Client, Post, PostAsset, Schedule, PublishAttempt, ProviderEvent, AuditEvent | `client_accounts`, `scheduled_posts` + immutable `post_revisions`, `post_media_items`, `upload_assets`, `publish_audit_logs`, `instagram_connections`, `memberships`, `idempotency_receipts`, `auth_sessions`; schedule fields live on the revision | keeps the brief's table names; approval binds to one immutable revision |
| `packages/api-contract` | separate package | **not created yet**; capability contract stays as specified in P0 and arrives with P2/P6 | no capability is enabled in P1, so a contract endpoint would only return “all false” |
| Default approval | no approval gate | per client: `client_accounts.requires_approval`. The synthetic Acme client has no gate; Birch requires approval | exercises both paths; the owner still decides the real policy |
| Roles | not specified | `viewer`, `editor`, `approver`, `admin` (matrix in foundation.md) | least privilege; awaits the FlipOS role mapping decision |
| Caption length | not specified | local storage cap `MAX_CAPTION_CHARS=10000`, **not** a provider limit | P0 forbids assuming Meta limits |
| Python / Node | unspecified | Python 3.12, Node 24 LTS, PostgreSQL 17 | supported releases with current wheels and images |
| Windows host Python | venv on the host | all Python runs in containers | Windows Application Control blocked the uv-managed `python.exe` (os error 4551) on this machine; containers match the WSL2/Linux target anyway |

Still open for the owner (unchanged from P0, plus): whether approvers may approve their own revision;
idempotency receipt retention (24 h default); session lifetime (12 h default); login rate limits
(10/min); whether a provider account may be connected to more than one client.

## Prompt 2 decisions (2026-12-19)

Operator detail is in [connections.md](connections.md). Nothing below is a verified Meta fact.

| Topic | Decision | Why |
|---|---|---|
| Login product | One provisional **Facebook Login with a linked Page** adapter behind a typed protocol (`providers/base.py`). Only a **simulated** implementation exists; `live` mode refuses to start | the product is unconfirmed (see "Facebook Login assumption" above); one adapter, no runtime fallback between products |
| Default mode | `INSTAGRAM_PROVIDER_MODE=disabled`; the simulator is an explicit per-run opt-in (`--profile sim` plus the mode variable) and is refused in production and alongside any `META_*` credential | missing credentials must not block development; a simulator must never be mistaken for live |
| Simulator contract | Our own paths, scopes (`sim_*`), refresh grant (`sim_refresh`) and lifetimes. Not modelled on any specific Graph version | the brief forbids assuming a Graph version, token lifetime, refresh operation or permission list |
| Identity namespaces | simulated provider IDs are stored as `sim:<id>` (DB CHECK); environment `simulated` vs `live` is immutable per row (trigger) | a simulated connection can never be promoted to live |
| Connections per client | at most one live (Active, Temporarily unavailable or Reconnect required) connection per client; replacing a different account needs explicit confirmation | brief; also keeps future scheduling unambiguous |
| Same account on two clients | **allowed** (not blocked) | open owner decision from Prompt 1; recorded, not enforced |
| Roles | `connection.read`: all roles; `connection.check`: editor, admin; `connection.manage` (connect, reconnect, choose, disconnect): admin only | connecting an account grants publishing reach, so it sits with membership management |
| Disconnect without a key | allowed; it only deletes credentials | a broken key ring must not trap a user with a connection they want gone |
| Token storage | AES-256-GCM, versioned key ring in the environment, AAD bound to purpose/client/row; never the session secret | maintained AEAD; rotation without downtime |
| Expiry | stored only when the provider states it; otherwise NULL and shown as "unknown" | never invent a lifetime |
| Health and renewal | on demand only (API button or CLI). Temporary failures retry and show "Temporarily unavailable"; only a confirmed revocation requires reconnecting | an outage is not revocation; no Redis or Celery until P5 |
| Callback | fixed path `/api/instagram/callback` through the web origin; result codes only in the redirect; fixed client-side copy for each code | browser-reachable origin; no reflected text; nothing secret in the final URL |

Still needed from the app owner (nonsecret): login product, approved permissions, Graph API version,
test account eligibility, registered callback URL. Until then no live callback or token has been
verified, and none will be attempted.

## Prompt 3 decisions (2026-12-19)

Operator detail is in [media.md](media.md). The validation limits are local demo values, not Meta facts.

| Topic | Decision | Why |
|---|---|---|
| Upload model | Upload **attempts** (`media_uploads`) separate from verified **assets** (`upload_assets`); one attempt yields at most one asset (unique `upload_id` / `asset_id`); lifecycle `ISSUED → RECEIVED → VERIFYING → READY`, plus `REJECTED`, `FAILED`, `EXPIRED`, `CANCELLED` | the brief; keeps media state out of the post state machine; temporary failure (`FAILED`) is distinct from invalid media (`REJECTED`) |
| Accepted bytes | completion copies staging to a uniquely named **snapshot**; only the snapshot is hashed and verified; the staging object is deleted and the PUT capability refuses closed uploads | a second PUT can never change accepted bytes; `ETag` is not a digest |
| Concurrency | per-client advisory lock (namespace 727003) for quota reservation, attachment and purge; never held during copies or parsing. Completion races are settled by a guarded `UPDATE … WHERE status='ISSUED' AND snapshot_key IS NULL`. Quota is released in the same statement that closes an upload (`COALESCE`), so exactly once | the brief; the quota CHECK is not deferrable, so close and release must be one statement |
| Queue | `media_jobs` table, `FOR UPDATE SKIP LOCKED`, expiring leases with a token checked on every write-back; dedicated `media-worker` service | no Redis until P5 (brief) |
| Worker sandbox | internal-only network, read-only root and source, tmpfs scratch, `cap_drop: ALL`, `no-new-privileges`, memory/CPU/pids limits; each parser a separate process with `setrlimit` and a process-group kill; ffmpeg single-threaded | untrusted media parsing; per-CPU decoder threads exhausted the address-space limit nondeterministically (found in testing) |
| Local PUT capability | HMAC (`MEDIA_SIGNING_KEY`, separate from `SESSION_SECRET`) over method, upload, key, expiry, content type and size; sent in **request headers**, not the URL | the Next.js dev proxy printed full request URLs (with `sig=`) in its own error lines; headers never reach URL logs |
| Upload path | browser → web origin `/api/*` proxy → API (local); `experimental.proxyClientMaxBodySize` raised to 101 MiB | same origin, cookies untouched; the default 10 MB proxy cap broke larger videos (found in the browser run) |
| R2 | presigned PUT binding type and length (S3 SDK, SigV4, `region=auto`), private bucket, CORS documented; **no fallback** to local when misconfigured | the brief; live behaviour unverified |
| PNG | the user asked that uploaded PNGs become JPEG: a **declared** PNG is converted explicitly (quality 92, metadata dropped, alpha flattened onto white) and the asset says so (`converted_from`, notes, UI badge); a PNG **named/declared as JPEG** is still rejected with a rename instruction | honours the request without silently transcoding mislabelled files (the brief forbids silent transcoding) |
| Other images | HEIC, WebP, GIF refused | no conversion asked for; keeps the parser surface small |
| Profiles | `local-demo-v1` for `FEED_IMAGE`, `CAROUSEL`, `REEL`, `STORY` (table in media.md); composition states `none`/`incomplete` (savable)/`complete`/`invalid` (refused) | the brief forbids guessing Meta limits; incomplete work must stay savable |
| Draft media | `format` and ordered asset IDs are part of create/update and of the idempotency hash; PATCH without `media` keeps items; every change writes a new immutable revision; the post stays `DRAFT` | the brief; reorder must be auditable |
| Retention | cleanup is a dry-run-first CLI; purged assets keep a `PURGED` row because revisions reference them | immutable history; bytes can still be reclaimed |
| Browser tests | run against an isolated Compose project (`flipos-e2e`, own volumes, no host ports), never the dev stack | demo and restart checks must not touch the developer's drafts |

Still open for the owner: the real per-format limits once a Graph version is chosen; client quota
values; retention periods; whether HEIC/WebP should be converted; R2 bucket, CORS origin and lifecycle
rules.

## Prompt 4 decisions (2026-12-20)

Operator detail is in [scheduling.md](scheduling.md). Nothing in this phase dispatches. `PENDING` is a
saved schedule.

| Topic | Decision | Why |
|---|---|---|
| Schema | migration `0004_scheduling_imports`, additive: schedule/target/approval/import columns on `scheduled_posts`, target identity and `profile_version` on `post_revisions`, new `import_previews`, `import_preview_assets`, `import_batches`, `import_records`; no backfill | the brief; existing drafts and revisions untouched |
| Destination identity | bind connection id **and** environment, opaque account id and connection generation, at schedule time and in every revision; a mismatch is 409 `target_changed`, never a substitution; a different account needs a new post | the brief; a reconnect or an account swap must never redirect saved work |
| What may be a destination | only an explicitly connected `simulated` account (`sim:` id, `ACTIVE`, provider mode `simulated`); seed placeholders, disconnected and live rows refused | "seed placeholders, disconnected targets and simulated ids must never become live destinations" |
| Generations | `scheduled_posts.generation` bumps on every user transition and every edit of a scheduled post; approval binds `(approved_revision_no, approved_generation)`; a dispatch task carries revision + both generations | old tasks and old approvals can be proven useless by comparing integers (eligibility predicate) |
| Approval | review-required clients cannot schedule directly; approval names the exact revision and is rechecked (destination, media, caption, time) at **database** time under locks; edit/reorder/reschedule clear it | the brief |
| Editing a scheduled post | allowed for `PENDING` and `AWAITING_APPROVAL`; same destination and generation required; re-validated; new revision; approval reset | keeps one validation path and makes approval reset unavoidable |
| One validation service | `scheduling/validate.py` (caption composition and limits, destination, time, media through the Prompt 3 profiles) is used by schedule, reschedule, approve, scheduled edits and imports | the brief; the same row cannot pass one path and fail another |
| Caption composition | final text = caption + blank line + the hashtags column joined by spaces; tags must already be `#word`; limits counted on the final text; never truncated | predictable output; the brief forbids truncation |
| Time | `zoneinfo`, gaps rejected, overlaps need an offset, offsets must exist, UTC round trip enforced; lead time checked against `SELECT now()` after locks; injectable clock (`scheduling/clock.py`) for tests | the brief; avoids app/DB clock skew deciding validity |
| Month listing | half-open `[local month start, next local month start)` in the display zone; a month start inside a DST gap uses the first instant after it | the brief; the display zone never moves an instant |
| Lock order | client advisory lock (727003, shared with media attach/cleanup) → post or preview row → destination row → membership/client (share) → assets (share) → posts by external id | one order for every writer, so no deadlocks between scheduling, imports, attach and cleanup |
| Import idempotency | durable on `import_batches (client_id, idempotency_key)` with a canonical request hash, not the TTL receipt table; same key + same request → original receipt even after expiry; different request → 409 | the brief: "identical retry returns the existing receipt even if the preview has expired" |
| Preview binding | server-side snapshot of actor, client, destination identity + generation, policy, client zone, versions, per-row canonical content (ordered asset ids + digests, instants) and the selection; commit re-reads all of it under locks and refuses on any difference | "commit only the reviewed snapshot" |
| Re-import identity | a row is `unchanged` when the id, format, composed caption, ordered media **digests** and instant match an import that nobody edited since; cancelled rows are kept cancelled, edited rows kept edited; a changed row under an existing id is an error | re-uploading the same files gives new asset ids but the same bytes; never restore or overwrite |
| Subsets | `external_ids` chooses rows at preview time; the commit cannot change it | "subset commits require a new explicit preview" |
| Cleanup during review | open, unexpired previews hold their assets (`import_preview_assets`) under the same client lock as cleanup | T4-19 |
| CSV | stdlib `csv` (strict), exact header, BOM allowed, byte/row/field limits before use, NUL refused; exports prefix `= + - @ tab CR` (and full-width forms) with `'` | the brief; formulas are data |
| Test hangs | a watchdog plugin (`tests/support/hangwatch.py`): per-test and suite budgets, last test and elapsed time, `file:line in func` stacks only, `pg_stat_activity` wait/lock summary with only the statement's first keyword, container memory/pids/fds; report written before an interrupt, then test-database backends are terminated, then exit 124 | the brief; diagnoses a hang without recording SQL values or credentials |
| Browser flows | drafts and connection flows moved to an isolated `flipos-e2e` sim-profile stack (`scripts/e2e-flows.sh`); monthly demo in `scripts/e2e-schedule.sh` | the dev drafts and connection rows must not change |

Still open for the owner: real per-format and caption limits once a Graph version is chosen; the
default lead time and horizon; whether imports should accept other zones per client; preview retention;
rate limits for imports.

## Prompt 5 decisions (2026-12-20)

Operator runbook: [dispatch.md](dispatch.md). Nothing in this phase publishes. The furthest state is
`AWAITING_PUBLISHER`.

| Topic | Decision | Why |
|---|---|---|
| Broker | Celery 5.7 on Redis 8 (pinned digest), JSON only, `acks_late`, `reject_on_worker_lost`, prefetch 1, no result backend, `max_retries=0`, remote control and gossip off; `global_keyprefix` per environment | small, well-understood transport; retries and state live in PostgreSQL, not in Celery |
| Source of truth | PostgreSQL. Transactional outbox: action + outbox row in one transaction; a relay sends outside any transaction; every consumer re-reads the action and post | a lost, duplicated or stale message can never create or skip work |
| Exactly once | the local effect is a row in `dispatch_executions` with a unique key on post, revision, schedule generation and step; claims take `fence + 1` and a lease; completion is conditional on the fence | at-least-once delivery, exactly-once effect |
| Clock | `clock_timestamp()` only (`dispatch/clock.py`), including outbox `next_attempt_at`, `sent_at` and heartbeat `seen_at` | no comparison of container clocks; one injectable clock for tests |
| Timing | prepare lead per format (image 120 s, carousel 600 s, video 900 s); handoff at DB time ≥ due; `MISSED` after due + 600 s (inclusive), never handed off late | the brief |
| No fake provider results | preparation is a labelled local simulation (`mode = 'simulated'` enforced by a CHECK); no container id, media id, `READY` or `PUBLISHED` is written; the handoff state is `AWAITING_PUBLISHER` | the brief |
| Shared eligibility | the Prompt 4 predicate (`scheduling/eligibility.py`) is called by sweep, claim, complete and handoff under the canonical lock order | one definition of "may this run" |
| Lock order | pause gate (advisory 727005: shared for dispatch, exclusive for pause writers) → post `FOR UPDATE` → connection `FOR SHARE` → action `FOR UPDATE` → `clock_timestamp()`; user paths take the client lock 727003 first | no deadlocks between users, sweeper, watchdog and workers; a pause is never raced |
| User edits | edit, reschedule and cancel of a held post supersede its open actions in the same transaction and clear dispatch fields; an edited post returns to `PENDING` or `AWAITING_APPROVAL` | late messages for an old revision become no-ops |
| Quarantine | `PUBLISHING` and `UNKNOWN_PUBLISH` are read-only for every dispatch path | an ambiguous publish must be reconciled, never retried |
| Failure handling | exponential backoff with jitter; `NEEDS_REVIEW` after max attempts or max deliveries; watchdog re-arms lost messages after a delivery deadline and expired claims after the lease | recovery needs no human for transient faults and stops for persistent ones |
| Fairness | per-client sweep quota and in-flight cap; measured p50/p95/max per client (T5-08) | one large client must not starve a small one |
| Pause | global, client and account scopes; audited; admin only (`dispatch.pause`); work in flight completes | an operator brake that does not corrupt state |
| Configuration | separate `DISPATCH_ENABLED` (default false); services in the `dispatch` Compose profile; a bad broker URL, a missing password or a disabled flag makes services idle with a reason; the broker URL is never printed or logged | the dev stack and `.env` stay unchanged; missing local secrets never block development |
| Connection renewal | not periodic in this phase: health checks only | renewal belongs with real tokens (Prompt 6+) |
| UI | `/schedule` shows planned vs observed times, reason, last error, backlog, pauses and heartbeats; no success colour exists; the final label says "simulation, not published" | "Never show green Published for a simulated handoff" |
| Migration | `0005_dispatch` is additive (columns plus 7 tables, status CHECKs); downgrade refuses, changing nothing, while a post is in a state 0004 cannot hold | the Prompt 4 data must survive unchanged (T5-18) |
| Failure tests | in-process tests with a frozen DB clock, plus live tests on a private `redis-server` and real Celery processes (SIGKILL, Redis stop); destructive demos run in the isolated `flipos-e2e-dispatch` project | never flush a shared Redis or touch the dev volumes |

## Prompt 6 decisions (2026-12-20)

Operator runbook: [publishing.md](publishing.md). Everything here targets the LOCAL simulator. The
real-shaped adapter is unverified and exists only under a mocked transport.

| Topic | Decision | Why |
|---|---|---|
| Scheduler | no second scheduler: container creation, polling, publish and reconcile are `dispatch_actions` with an exact `work_key`, driven by the Prompt 5 sweep, outbox, lease and fence | one set of recovery rules; an old message is a no-op |
| Final intent | a `COMMITTED` `publish_intents` row with a random permit is the only thing that grants a send; `SENDING` is reachable only from `COMMITTED`, once (DB trigger); the request is made after that commit; the `PUBLISH` action is never re-armed | one committed intent, one send; uncertainty cannot loop |
| Uncertainty | any non-success answer to the one request, a dead sender after `SENDING`, or a lost response becomes `UNKNOWN_PUBLISH`; an intent that never reached `SENDING` becomes provably unsent (`WITHHELD`/`ABANDONED`) | the system must never guess in either direction |
| Reconciliation | reads the exact container of the intent only; `PUBLISHED` with an id confirms, without an id gives `PUBLISHED_ID_PENDING`, everything else is inconclusive; clients cannot assert any outcome | evidence comes from the provider, not from a user |
| Barrier | `scheduled_posts.publish_barrier_at` plus a trigger: after an intent no edit, reschedule, cancel, retry, reconnect or recovery can change the schedule identity or move the post out of the intent statuses; `PUBLISHED`/`PUBLISHED_ID_PENDING` cannot be entered without a barrier and authoritative evidence; a known media id never changes; intents and evidence are append-only | bypasses closed at the database, not only in handlers |
| Removed paths | the user `reconcile_*` transitions, worker fall-through for unknown steps (now `unsupported_step`), and READY/PUBLISHING placeholder transitions | no client evidence; fail closed |
| No idempotency | no idempotency header, no assumption that repeating a `creation_id` is safe, no write retries; a create with a lost answer becomes `CREATE_UNKNOWN` and a new build, the old container stays visible as an orphan | Meta documents no idempotency |
| Quota | one observation per (environment, account); `HELD`/`UNCERTAIN` reservations counted under an advisory lock; stale, missing or changed-shape readings defer with a visible reason; uncertain reservations are never released blindly | no oversubscription, no guessed quota; external publishers remain a known gap |
| Media delivery | a fresh internal-origin signed URL per create; the simulator fetches over HTTP, streams, hashes and is bounded; exact origin, no redirects; the application checks the same URL (digest, size, content type) before the create | the bytes the provider sees are the bytes that were verified |
| Provider client | typed operations (create, status, publish, quota), allow-listed origin, no redirects, bounded deadlines; `provisional_live_client` accepts only `httpx.MockTransport` and `get_client()` can only return the simulator client | no socket-capable live client can be built, under any flag combination |
| Flags | `PUBLISH_SIMULATION_ENABLED=false` by default; refused in production; historical `AWAITING_PUBLISHER` rows are never sent; the fault/ledger routes need `SIM_ADMIN_CONTROLS=true` (default false, enabled only by the isolated overlay and tests) | the old flow is unchanged when off |
| Labels | the only `success` tone is a simulated publication, always beside "simulation · no real Instagram post"; `PUBLISHED_ID_PENDING` says the id is unavailable and shows none | never look like a real post |
| Migration | `0006_publishing` is forward and additive: new nullable post columns, 6 tables, triggers, wider `step` and a `work_key` in the work identity; downgrade refuses while any publish state exists | Prompt 5 history must survive unchanged (T6-24) |
| Dispatch head | `dispatch/health.py::EXPECTED_HEAD` is pinned to the migration head by a test | the first live run found the loops idling on a stale `0005` |

## Deployment readiness decisions (2026-12-21)

Guides: [deployment.md](deployment.md), [live-meta.md](live-meta.md), [audio.md](audio.md).

| Topic | Decision | Why |
|---|---|---|
| Login product | Facebook Login only | the company's accounts are linked to Pages; one path is easier to verify |
| Real publishing | needs live mode, `LIVE_PUBLISHING_ENABLED`, an exact authorization phrase, an approved account id, R2 and the dispatcher; the account list and switch are checked again just before sending | one wrong setting must not publish |
| Uncertain results | the Prompt 6 rules apply unchanged to real accounts | Meta documents no idempotency |
| Media delivery | signed R2 links to the exact verified object | the bucket stays private |
| Audio | mixed into a new file by the media worker; the original is kept; the finished file goes through the normal checks | what people hear in the preview is what is published |
| Instagram audio | built, off by default | depends on the account and the country, and is not verified |
| Hosting | one server with Compose and Caddy, separate internal networks | smallest set-up that keeps the database and Redis private |
| Outbound access | limited in the application, not by domain in Compose | Compose cannot filter by domain; the guide says how to add it |
