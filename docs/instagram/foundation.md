# Phase 1 foundation: schema, authorization, state machine, idempotency, migrations

Scope: what Prompt 1 built and the rules later phases must keep. The code is authoritative. The state
table below is generated from `apps/api/src/flipos_instagram/domain/states.py`.

## Versions

| Component | Version | Source |
|---|---|---|
| Python | 3.12.16 (image `python:3.12-slim`) | `apps/api/.python-version`, `requires-python >=3.12,<3.13` |
| FastAPI / Starlette | 0.168.3 / 1.11.1 | `apps/api/uv.lock` |
| Pydantic / pydantic-settings | 2.14.4 / 2.16.4 | ” |
| SQLAlchemy / Alembic | 2.1.10 / 1.20.1 | ” |
| psycopg (v3, binary) | 3.3.10 | ” |
| uvicorn / argon2-cffi | 0.58.0 / 25.1.0 | ” |
| pytest / httpx / ruff | 9.2.0 / 0.29.0 / 0.17.8 | ” (dev group) |
| uv (image tool) | 0.12 | `apps/api/Dockerfile.dev` |
| PostgreSQL | 17.12 (`postgres:17-alpine`) | `compose.yaml` |
| Node | 24 LTS (`node:24-slim`, 24.24.0) | `apps/web/Dockerfile.dev`, `engines` |
| Next.js / React | 16.5.3 / 19.3.1 | `apps/web/package-lock.json` |
| Tailwind CSS | 4.3.5 (`@tailwindcss/postcss`) | ” |
| TypeScript / Vitest | 5.9.3 / 5.1.2 | ” |
| Playwright (optional e2e image) | 1.66.1 | `scripts/e2e-ui.sh` |

These were the latest stable, mutually compatible releases on 2026-12-19. TypeScript 7.x exists, but
5.9 was chosen as the conservative line for Next 16. One package covers both API and future worker
code: `flipos_instagram`.

## Tables created in Prompt 1 (migration `0001`)

| Table | Purpose | Tenant guard |
|---|---|---|
| `users` | local accounts (`auth_issuer='local-only'`), argon2id hashes, lowercase email | global |
| `client_accounts` | tenants: IANA `timezone`, `requires_approval` | is the tenant |
| `memberships` | user ↔ client with `role`; unique `(user_id, client_id)` | FK to both |
| `auth_sessions` | server-side sessions; only an HMAC of the cookie token is stored; `active_client_id` | membership re-checked on every request |
| `instagram_connections` | target IG identity per client: opaque `provider_account_id`, `display_username` used for display only | unique `(id, client_id)` |
| `upload_assets` | asset metadata (uploads arrive in P3) | unique `(id, client_id)` |
| `scheduled_posts` | the post: status, format, target, revision pointers, approval, schedule copy, worker/lease fields, provider state, publication evidence, failure category and message | composite FK `(target_connection_id, client_id)` |
| `post_revisions` | **immutable** content snapshot: composed text, format, target, UTC instant, IANA zone, wall time, offset | composite FK `(post_id, client_id)` |
| `post_media_items` | **immutable** ordered asset refs per revision; unique `(revision_id, position)` | composite FKs to revision and asset with the same `client_id` |
| `publish_audit_logs` | **append-only** events, with safe `details` only | composite FK `(post_id, client_id)` |
| `idempotency_receipts` | `(client_id, target, operation, key)` → payload hash and stored response | FK client |

Database-enforced rules (tests in `tests/integration/test_db_constraints.py`):

- A media item cannot point at another tenant's asset or revision, because both composite FKs carry
  `client_id`.
- Positions are unique per revision and must be `>= 1`.
- `post_revisions`, `post_media_items` and `publish_audit_logs` reject UPDATE and DELETE through the
  trigger `flipos_forbid_mutation`.
- A post can only be outside `DRAFT`, `AWAITING_APPROVAL` or `CANCELLED` once it has
  `scheduled_at` and `target_connection_id` (`ck_scheduled_posts_scheduled_needs_target_and_time`).
- `PUBLISHED` requires `provider_media_id` and `published_at` (actual evidence). `RETRY_WAIT` requires
  `resume_step`.
- A known provider media ID is unique per `(client, target)` (partial unique index).
- Revision numbers are unique per post. Schedule fields on a revision are all present or all absent.
- Time: all instants are `TIMESTAMPTZ` in UTC. A revision also stores `tz_name` (IANA),
  `local_wall_time` (as entered) and `utc_offset_minutes` (as resolved). `created_at`, `updated_at`
  and receipt expiry use database `now()`. Due checks in P4/P5 must compare against database time,
  never the worker clock.

Indexes: due work `ix_scheduled_posts_due (scheduled_at) WHERE status='PENDING'`; next action
`ix_scheduled_posts_next_action`; client calendar `ix_scheduled_posts_calendar (client_id, scheduled_at)`;
lease expiry; client list `(client_id, created_at DESC, id)`; audit `(client_id, created_at DESC, id)`
and `(post_id, id)`; receipt expiry.

### Deferred tables (created by the phase that uses them)

| Table | Phase | Will hold | Required constraints |
|---|---|---|---|
| `publish_attempts` | P5 | one row per dispatch attempt: revision, generation, lease token, request/response digests | partial unique: one **active** attempt per `(post_id, revision_no)` |
| `outbox_events` | P5 | transactional outbox for dispatch | unique dispatch event identity `(client_id, post_id, generation, event_type)`; index on unprocessed rows |
| `provider_events` | P6 | provider responses (redacted) | FK `(post_id, client_id)` |
| `import_records` | P3/P4 | bulk import rows | `client_id` composite FKs; reads gated by `import.read` |
| ~~token columns / `connection_secrets`~~ | P2 | **built in Prompt 2** as `connection_credentials`, `oauth_attempts`, `oauth_selection_candidates` (migration `0002`); see [connections.md](connections.md) | never returned by any API |

No endpoint exists for these yet: there are no placeholder or fake-success routes.

## Authorization

Identity comes only from the session cookie, looked up server-side. Tenant and role come only from
`memberships`, read on every request (`auth.py`). A client the caller is not a member of returns
**404**, exactly as a missing one does. A member without the needed action gets **403**. Bodies are
`extra="forbid"`, so smuggled `role` or `client_id` fields return 422.

| Action | viewer | editor | approver | admin |
|---|:-:|:-:|:-:|:-:|
| post.read, asset.read, import.read | ✓ | ✓ | ✓ | ✓ |
| post.create, post.update, post.submit, post.schedule, post.cancel, asset.upload, import.create | | ✓ | | ✓ |
| post.approve, audit.read | | | ✓ | ✓ |
| post.resolve, post.reconcile, membership.read, membership.manage | | | | ✓ |
| connection.read (Prompt 2) | ✓ | ✓ | ✓ | ✓ |
| connection.check (Prompt 2: on-demand health check) | | ✓ | | ✓ |
| connection.manage (Prompt 2: connect, reconnect, choose account, disconnect) | | | | ✓ |

Admins cannot demote the last admin of a client (409 `last_admin`). Open company decision: whether
an approver may approve their own revision. That is allowed today and noted for the owner.

Sessions and CSRF: the HttpOnly `flipos_session` cookie (`SameSite=Lax`, `Secure` when
`COOKIE_SECURE=true`) holds a random token, and the DB stores only its HMAC. Every unsafe
cookie-authenticated request needs `X-CSRF-Token` equal to `HMAC(secret, session_id)`, returned by
login and by `GET /api/auth/session`. Unsafe requests whose `Origin` is not in `CORS_ORIGINS` are
refused. CORS lists explicit origins with credentials; `*` is rejected at startup. Rate limits:
login allows 10/min per IP and 10/min per email; mutations allow 120/min per session. Both are kept
in process memory, so they are per API process and reset on restart. They move to Redis when Redis
arrives (P5).

## Post state machine

Terminal: `PUBLISHED`, `CANCELLED`, `FAILED`. Only `DRAFT` is editable. Editing creates a new
immutable revision. Approval records `approved_revision_no`, and `approve` must name the exact
current revision. `UNKNOWN_PUBLISH` can only leave through `reconcile_*`, never back into dispatch.
`RETRY_WAIT` carries `resume_step` (PREPARE / CREATE_CONTAINER / POLL_CONTAINER / PUBLISH).
Transitions that leave `DRAFT` (`request_approval`, `schedule`, `approve`) run schedulability
validation. Today that always fails for a caption-only draft, with `instagram_identity_required`,
`media_required` and `schedule_time_required`, so **nothing can be scheduled in Phase 1**. `schedule`
directly from DRAFT is refused when the client requires approval.

| From | Action | To | Actor | Permission |
|---|---|---|---|---|
| DRAFT | request_approval | AWAITING_APPROVAL | user | post.submit |
| DRAFT | schedule | PENDING | user | post.schedule |
| AWAITING_APPROVAL | withdraw | DRAFT | user | post.submit |
| AWAITING_APPROVAL | reject | DRAFT | user | post.approve |
| AWAITING_APPROVAL | approve | PENDING | user | post.approve |
| PENDING | unschedule | DRAFT | user | post.schedule |
| DRAFT, AWAITING_APPROVAL, PENDING, QUEUED, READY, RETRY_WAIT, BLOCKED_AUTH, NEEDS_REVIEW, MISSED | cancel | CANCELLED | user | post.cancel |
| BLOCKED_AUTH | resume_after_reconnect | PENDING | user | post.schedule |
| NEEDS_REVIEW | resolve_to_pending | PENDING | user | post.resolve |
| NEEDS_REVIEW | resolve_to_draft | DRAFT | user | post.resolve |
| MISSED | reschedule | DRAFT | user | post.schedule |
| UNKNOWN_PUBLISH | reconcile_published | PUBLISHED | user | post.reconcile |
| UNKNOWN_PUBLISH | reconcile_inconclusive | NEEDS_REVIEW | user | post.reconcile |
| UNKNOWN_PUBLISH | reconcile_failed | FAILED | user | post.reconcile |
| PENDING | enqueue / miss | QUEUED / MISSED | system | – |
| QUEUED | requeue_lost_lease / start_preparing | PENDING / PREPARING | system | – |
| PREPARING | prepared / prepare_retry / prepare_blocked_auth / prepare_needs_review / prepare_failed | READY / RETRY_WAIT / BLOCKED_AUTH / NEEDS_REVIEW / FAILED | system | – |
| READY | start_publishing | PUBLISHING | system | – |
| PUBLISHING | publish_succeeded / publish_unknown / publish_retry_proven_unsubmitted / publish_blocked_auth / publish_failed | PUBLISHED / UNKNOWN_PUBLISH / RETRY_WAIT / BLOCKED_AUTH / FAILED | system | – |
| RETRY_WAIT | retry_resume / retry_exhausted / retry_needs_review | QUEUED / FAILED / NEEDS_REVIEW | system | – |

System transitions have no HTTP route; the P5 worker will use the same table. Recovery actions per
status are in `RECOVERY_ACTIONS`. A `FAILED` post is recovered by duplicating it as a new draft; the
failed row stays as history.

Provider container state (`provider_container_id`, `provider_container_state`) is stored separately
from `status` as opaque strings. No Meta status values are assumed.

## Idempotency and optimistic concurrency

- `POST /api/clients/{id}/drafts` **requires** `Idempotency-Key`: 1–128 characters from
  `[A-Za-z0-9._:-]`. PATCH and transitions accept the header as an option.
- Scope: `(client_id, target, operation, key)`. The target is `client:<id>` for creates and
  `post:<id>` for updates and transitions.
- The receipt row is inserted with `ON CONFLICT DO NOTHING` **in the same transaction** as the
  effect. A concurrent duplicate blocks on the unique index until the first commits, then replays the
  stored response with the header `Idempotent-Replayed: true`. The result is one post and one receipt.
- The canonical payload hash is SHA-256 over the operation, the target and the sorted JSON body. The
  same key with a different payload returns 409 `idempotency_key_reused`, and the original is
  untouched.
- Authentication, CSRF, membership and role are checked **before** any replay.
- Failed requests leave no receipt. Receipts expire after `IDEMPOTENCY_TTL_HOURS` (default 24). An
  expired receipt is replaced on next use. Bulk cleanup is a P5 worker job.
- Edits carry `expected_revision`. The update is a single
  `UPDATE … WHERE current_revision_no = :expected`, so exactly one concurrent writer wins and the
  other gets 409 `revision_conflict` with `details.current_revision`. Transitions carry
  `expected_version` (row version) and fail with 409 `version_conflict`.

## Error contract

Every error is `{"error": {"code", "message", "fields": [{"path", "code", "message"}], "request_id", "details?"}}`,
declared in OpenAPI on every route (`/docs` in development). Messages are safe to show. Internal
errors log the request ID and return `internal_error` with no detail. `X-Request-ID` is echoed when
it is supplied in a safe format, and generated otherwise.

| Code | HTTP | Meaning |
|---|---|---|
| unauthenticated | 401 | no or expired session |
| invalid_credentials | 401 | sign-in failed (same text for unknown email and wrong password) |
| csrf_failed / origin_not_allowed | 403 | missing or wrong CSRF token, or foreign Origin |
| forbidden | 403 | role lacks the action |
| not_found | 404 | missing, **or belongs to another tenant** |
| idempotency_key_required | 400 | create without a key |
| idempotency_key_reused | 409 | same key, different payload |
| revision_conflict / version_conflict | 409 | stale editor or stale transition |
| invalid_transition | 409 | action not legal from the current state, or blocked by client policy |
| last_admin | 409 | would leave a client without an admin |
| validation_failed | 422 | body, query or header invalid; `fields[].path` like `body.caption` |
| not_schedulable | 422 | post lacks identity, media or time |
| rate_limited | 429 | see `Retry-After` |
| internal_error | 500 | logged with request ID |

Readiness (`/health/ready`) returns its own `{"status","checks"}` shape with 200 or 503.

## Migrations: running, rollback, forward recovery

- **Normal path:** `docker compose up` runs the one-shot `migrate` service: wait for the DB, take a
  PostgreSQL advisory lock, run `alembic upgrade head`, exit. The API starts only after that
  succeeds. Re-running at head is a no-op (verified on seeded data).
- **Manual:** `docker compose run --rm migrate` or `docker compose exec api flipos migrate`.
- **Before risky migrations:** `docker compose exec db pg_dump -U flipos flipos > backup.sql`.
- **Rollback:** `docker compose exec api alembic downgrade -1`. For `0001` this drops every table,
  which is **data loss**. Use it only on throwaway databases (the test suite does this on a scratch
  DB).
- **Forward recovery (preferred):** never edit a revision that has already run anywhere. Write a new
  revision that repairs the schema or data, test it on a scratch DB seeded at the previous head, then
  roll it out with the normal path. If a migration fails mid-way, PostgreSQL's transactional DDL
  rolls that revision back. Fix it and re-run `migrate`.
- **Rule for later phases:** each new revision ships with a test that upgrades a scratch DB to the
  *previous* head, inserts representative rows, upgrades to the new head and asserts the rows
  survive. `test_previous_revision_upgrade_hook_is_ready` fails as soon as a new head appears without
  that test. Models and migrations must match (`compare_metadata` is empty), which is also tested.
