# FlipOS Instagram Scheduler — Progress

## Current phase

**Deployment readiness (2026-12-21): built locally, not deployed, not verified against Cloudflare or Meta.** Next step for a
person: add the credentials and follow [deployment.md](deployment.md). The Prompt 5 text below is kept as it was.

## Deployment readiness record (2026-12-21)

### What exists now

- Real Facebook Login provider: sign-in, encrypted tokens, account discovery, image, carousel, Reel, Story, quota, status
  checks. Real publishing needs four separate switches and an approved account id; it is off by default.
- Cloudflare R2: private bucket, exact signed uploads, signed delivery links, `r2-check` and `r2-cors`.
- Audio: company music library, mixing in the media worker, image to Reel, and Instagram's own audio behind a switch.
- `flipos config-check` lists missing settings by name. `create-client` and `create-admin` replace the sample login.
- `compose.production.yaml`, production Dockerfiles, Caddy, `scripts/production.sh`. Migration `0007`.

### Checks run

| Check | Result |
|---|---|
| API suite, 5 parallel parts | failures only in the tests listed below; each was fixed and passed when run again by itself. The whole suite was not run again afterwards |
| New tests: live provider and R2 against mocks, audio with real FFmpeg, configuration | pass |
| `ruff check src tests` | pass |
| Web type check, 35 unit tests, production build | pass |
| Web production server with development packages removed | starts, `/login` answers 200 |
| `docker compose config` for development and production | pass |
| Production images and the running production stack | **not verified**: the image build stopped because the computer's disk was full |
| Browser check of the new Audio section | **not run** |
| Real R2 bucket, real Meta app, real Instagram post | **not run**: no credentials |

### Failures found on the way

- Two old tests failed on the unchanged code as well: two simultaneous "upload complete" calls could answer 409 (a real fault,
  fixed in `media/uploads.py`), and an import test depended on today's date (test fixed).
- The kill test T5-10 ended the worker too early under load; the test now waits for the right moment. T5-12 failed once under
  heavy load and passed when repeated.
- Mono sound was mixed 3 dB too quietly; found by the new volume test and fixed.

---

## Earlier phase

**Prompt 5: durable background scheduling and crash recovery (simulation only). Complete locally. Stop here.** Next is Prompt 6. Live publishing remains disabled.
`INSTAGRAM_PROVIDER_MODE=disabled` and `DISPATCH_ENABLED=false` are the defaults and what the dev stack runs. The dev database is migrated to `0005`. No Meta, R2, cloud or company credentials were used. No remote, push, deployment, message or provider call was made. A scheduled post can now be prepared locally and handed off at its due time to `AWAITING_PUBLISHER`; that is **not** published. Evidence comes in five kinds, never mixed:
- **simulated OAuth and simulated destinations** (Prompts 2, 4 and 5);
- **local media**;
- **local scheduling and dispatch** (real PostgreSQL, real Redis and Celery processes on a private instance, a frozen clock in some tests);
- **stubbed R2**;
- **unverified live** (nothing live was attempted).

---

## Prompt 5 record (2026-12-20)

Same machine and approach: Windows 11 host, Docker Desktop (WSL2 engine), every tool in a container.
Operator runbook: [dispatch.md](dispatch.md). Decisions:
[decisions.md § Prompt 5](decisions.md#prompt-5-decisions-2026-12-20).

**Scope kept:** nothing was published and Meta was never contacted. No container id, media id,
`READY` or `PUBLISHED` is ever written by this code. The furthest state is `AWAITING_PUBLISHER`.
Nothing was pushed or deployed. The dispatcher is off by default (`DISPATCH_ENABLED=false`,
`INSTAGRAM_PROVIDER_MODE=disabled`). The dev `.env` was not changed.

### What exists now

- **Migration `0005_dispatch`**: additive. It adds four columns to `scheduled_posts` and 7 tables
  (`dispatch_actions`, `dispatch_outbox`, `dispatch_executions`, `dispatch_deliveries`,
  `dispatch_pauses`, `dispatch_control_events`, `dispatch_heartbeats`) plus status checks. Downgrade
  refuses, changing nothing, while a post is `PREPARED`, `AWAITING_PUBLISHER` or has `next_action = HANDOFF`.
- **Dispatcher** (`dispatch/`): sweeper, transactional-outbox relay, Celery worker (Redis transport only)
  and watchdog. Leases and fences, one canonical lock order, PostgreSQL time as the only clock, a
  10-minute grace then `MISSED`, per-client fairness, backoff with jitter, pause controls at global,
  client and account scope, heartbeats and a status summary. Logs carry ids and codes only.
- **API and CLI**: `GET /clients/{id}/dispatch`, `POST .../dispatch/pause|resume`, a dispatch view on
  every draft; `flipos dispatch-loop|dispatch-worker|dispatch-status|dispatch-pause|dispatch-resume|dispatch-health`.
- **Compose**: `redis` (pinned digest, password, no persistence) and four dispatch services, all in the
  `dispatch` profile, so a plain `docker compose up` is unchanged.
- **Web**: `/schedule` operator panel (backlog, pauses, heartbeats, admin pause/resume) and a per-post
  planned-vs-observed view. There is no success colour; the final label says "simulation, not published".
- **Docs**: README section, this record, decisions, and the `dispatch.md` runbook.

### Test ledger (T5-01 to T5-20)

"In-process" = real PostgreSQL, frozen database clock, fake broker. "Live" = real PostgreSQL, a private
`redis-server` and real Celery and loop processes.

| Case | Result | Where |
|---|---|---|
| T5-01 parallel sweeps and relays make one action and one send per post | PASS | in-process |
| T5-02 crash inside sweep commits nothing; crash after commit loses nothing | PASS | in-process |
| T5-03 relay crash before/after send, lost message | PASS | in-process |
| T5-04 expired claim fenced out, cannot overwrite the newer attempt | PASS | in-process |
| T5-05 cancel, reschedule, edit, unschedule while queued/preparing/prepared | PASS | in-process |
| T5-06 no local clock for a gate; premature handoff waits for DB due time | PASS | in-process |
| T5-07 outage marks `MISSED`, inclusive deadline; 40-minute outage releases no late work | PASS | in-process |
| T5-08 fairness (in-process) and measured latency (live) | PASS | both |
| T5-09 idle with a reason when off; production refuses fault injection | PASS | in-process |
| T5-10 SIGKILLed worker mid-preparation, recovered exactly once | PASS | live |
| T5-11 Redis hard stop loses messages; everything still completes once | PASS | live |
| T5-12 real processes prepare early, hand off at DB due time; keys prefixed; no secrets in logs | PASS | live |
| T5-13 pause scopes, authorization, CSRF, cross-client, in-flight gate | PASS (4 tests) | in-process |
| T5-14 disconnect mid-queue; edit while queued | PASS | in-process |
| T5-15 uncertain publish states are read-only | PASS | in-process |
| T5-16 periodic health never renews; outage and revocation between claim and complete | PASS | in-process |
| T5-17 forged and foreign messages; logs and status carry ids and codes only | PASS | in-process |
| T5-18 real Prompt 4 data upgrades 0004 to 0005 unchanged | PASS | test DB, and a scratch copy of the real dev DB |
| T5-19 isolated demo with worker kill, Redis restart, browser closed | PASS on run 5 (runs 1 to 4 did not pass, below) | `scripts/e2e-dispatch.sh` |
| T5-20 lost deliveries bounded then `NEEDS_REVIEW`; backoff, never redriven | PASS | in-process |

Nothing is marked BLOCKED. NOT RUN: a live Meta or R2 check (impossible here; see gaps).

**T5-08 measured** (live, per-client 5, in-flight 3, two solo workers; written to
`apps/api/.test-diagnostics/t5-08-latency.json`):

| Client | Claim p50 / p95 / max (s) | Handoff p50 / p95 / max (s) |
|---|---|---|
| big (24 posts) | 2.152 / 3.355 / 3.449 | 2.463 / 4.079 / 4.138 |
| small (3 posts) | 1.401 / 1.409 / 1.409 | 1.386 / 1.414 / 1.414 |

### Verification results

| Check | Result |
|---|---|
| Full API suite (hangwatch on): `pytest -p no:cacheprovider -o addopts='' -q -rs` | **237 passed, 1 skipped** (the opt-in hangwatch demo), 1 warning, 793 s, no watchdog trip |
| Ruff `src tests migrations devtools` | clean after fixing 7 findings in my new tests (see failures); re-run the three affected files: 46 passed |
| Web | typecheck clean; **22 tests passed (4 files)**; `next build` compiled; routes `/drafts`, `/imports`, `/login`, `/schedule`, `/settings/instagram`, `/drafts/[id]` |
| `e2e-flows.sh`, `e2e-media.sh` (30 MB PUT through the web origin), `e2e-schedule.sh` | **all PASS on their first run**; log-redaction and no-publish-request checks pass; 0 `flipos-e2e` containers left |
| `e2e-dispatch.sh` run 5 | **PASS**: 3 posts; executions exactly 1 per step; prepare `delivery_seq` 2 (re-armed after the Redis loss); handed off at or after due; label "simulation, not published"; 0 media/publish requests to the simulator; Redis keys all under `flipos:dispatch:`; the Redis password in no log line (334 lines) |
| Dev DB `0004 to 0005` | private backup `backups/dev-pre-0005-20261220T073706Z.dump` (100,281 bytes, git-ignored) first. A scratch copy restored from it was migrated and compared (T5-18b): old columns identical. Then the real DB: **0005**, API `/health/ready` 200 (`current 0005`) |
| Preserved data | the 5 drafts: same ids, status `DRAFT`, versions, and md5 of every pre-0005 column; all other tables unchanged (counts and md5, including `auth_sessions`); 7 new dispatch tables are empty |
| End state | `mode=disabled`, `live_publishing=False`, `dispatch: enabled=False`, `.env` has no dispatch keys, api and db healthy, media-worker and web up, volumes untouched, 0 leftover test or scratch databases, 0 `flipos-e2e*` containers |
| Dev routes | `/drafts`, `/schedule`, `/imports`, `/login`, `/settings/instagram` 200; `/api/auth/session` 401. The earlier route 404s did not recur |

### Failed or invalid first runs (kept on purpose)

- **Baseline run 1** (before changes): 124 passed, then the hangwatch watchdog fired at 535 s. Cause: a
  311 s slow checkpoint while `DROP DATABASE` waited, during a concurrent image build.
- **Baseline run 2**: invalid, because I edited source mid-run. Stopped and cleaned.
- The **Prompt 3 two-hour suite hang is still unexplained**; hangwatch is a diagnostic, not a fix.
- Migration `0005` smoke run: constraint-name doubled by the naming convention. Fixed with `op.f()`.
- Second smoke run: `DetachedInstanceError` in `worker.prepare`. Fixed.
- A clock review found three defaults using the application or `now()` clock (outbox, relay `sent_at`,
  heartbeat). All moved to the database clock.
- First in-process run: 21 passed, 10 failed. Causes: non-deterministic post order and a leftover
  announcement in T5-03; the Phase 4 five-minute rule (`time_not_in_future`) in T5-05 and T5-14; a
  static check matching docstring words (T5-06); outcome text cut at 32 characters (T5-09); `dispatch.pause`
  never added to the admin set (T5-13); two tests using the harness without its fixture; a miscounted
  malformed total (T5-17). Second run: 31 of 32; one post inside its own prepare window (T5-13).
- T5-18 first run: my asset count was off by one. Fixed.
- **Demo run 1**: failed. Health checks timed out (8 s) because starting Python takes about 12 s on a
  half-CPU container; the checks now compare the age of a marker file the process refreshes after each
  committed heartbeat.
- **Demo run 2**: the fault sequence worked, then the driver was rate limited (429) by logging in on
  every poll; it now logs in once. The API also now reports the dispatcher's real on/off state.
- **Demo run 3**: I stopped it at your interrupt; it had already reached `AWAITING_PUBLISHER`, and I
  checked the result by hand. **Run 4** never started because of an overlapping teardown (name conflict);
  I removed only that project and re-ran. **Run 5 passed.**
- The first leak-scan regex flagged masked broker URLs (`redis://:**@`, `[redacted]`); it now ignores
  masked forms and still flags an unmasked password.
- Full suite: Ruff reported 7 style findings in my new tests (RUF043, RUF015, RUF059, RUF046, B007,
  SIM105 twice). Fixed and the affected files re-run.
- A `flipos_test_*` database was left by an aborted run. It was idle and was dropped.

### Open items and gaps

- **T1-11** has its migration evidence now (0005 applied to a scratch copy, then to the dev DB, with
  fingerprints). **T1-01 stays open.**
- Still not verified live: Meta (nothing live was attempted) and Cloudflare R2. The mid-upload
  interruption case from Prompt 3 remains a documented gap.
- Fences protect database writes only. The real provider call in Prompt 6 needs its own idempotency key
  and reconciliation (see dispatch.md).
- Connection renewal is not periodic (health checks only).
- The working tree now reports as a git repository with one commit ("Initial commit") that I did not
  create. I made no commits and did not push.

### Changed files

Created:
- `apps/api/src/flipos_instagram/dispatch/` (`clock`, `faults`, `core`, `sweep`, `relay`, `worker`,
  `watchdog`, `celery_app`, `health`, `loop`, `connhealth`, `pause`, `view`), `api/dispatch.py`
- `apps/api/migrations/versions/0005_dispatch.py`, `apps/api/devtools/dispatch_demo.py`
- `apps/api/tests/`: `support/dispatchflow.py`, `support/dispatchrig.py`, `integration/test_dispatch.py`,
  `integration/test_dispatch_live.py`
- `apps/web/components/DispatchState.tsx`, `scripts/e2e-dispatch.sh`, `docs/instagram/dispatch.md`

Modified: `compose.yaml`, `compose.e2e.yaml` (comments), `.env.example`, `scripts/bootstrap-env.sh`,
`README.md`, `apps/api/pyproject.toml`, `uv.lock`, `Dockerfile.dev`, API `settings.py`, `models.py`,
`schemas.py`, `cli.py`, `main.py`, `logredact.py`, `domain/states.py`, `domain/permissions.py`,
`services/drafts.py`, `scheduling/service.py`, `scheduling/eligibility.py`, the hangwatch plugin,
`tests/integration/test_migrations_and_seed.py` (head `0005`, T5-18), web `lib/schedule.ts`,
`lib/schedule.test.ts`, `lib/api.ts`, `components/SchedulePanel.tsx`, `app/schedule/page.tsx`,
`docs/instagram/decisions.md`, `docs/instagram/progress.md`.

Local, git-ignored: `backups/dev-pre-0005-20261220T073706Z.dump`.

### Commands to try

```bash
bash scripts/e2e-dispatch.sh          # isolated, real Redis + Celery, ~10 minutes, removes itself
docker compose exec api flipos dispatch-status
docker compose exec api flipos dispatch-pause --global --reason "maintenance"
```

## Prompt 4 record (2026-12-20)

Same machine and approach: Windows 11 host, Docker Desktop (WSL2 engine), every tool in a container.
This is not a git repository, so there is no diff or commit. Operator guide:
[scheduling.md](scheduling.md). Decisions:
[decisions.md § Prompt 4](decisions.md#prompt-4-decisions-2026-12-20).

### What exists now

- **Single-post scheduling** (`api/scheduling.py`, `scheduling/`):
  - Actions: schedule, submit, approve, reschedule and cancel on a draft.
  - Listing: a paginated range listing by month or `from`/`to` in a chosen zone.
  - Validation: one service (`scheduling/validate.py`) applies the time rules: no nonexistent local
    time, an explicit offset for ambiguous times, a minimum lead and a maximum horizon.
  - Destinations: only an explicitly connected, confirmed **simulated** account. Seed placeholders,
    disconnected rows and mismatched `sim:` ids are refused.
  - Revisions stay immutable.
  - `generation` increases on every transition and on every edit of a scheduled post. Approval binds to
    the revision and generation, so an edit or a reorder resets it.
  - `scheduling/eligibility.py` holds the predicate that Prompt 5 must call before any dispatch.
- **Monthly CSV import** (`api/imports.py`, `scheduling/csvio.py`, `scheduling/imports.py`):
  - The header is exactly `external_id,format,asset_names,caption,hashtags,local_date,local_time,timezone,utc_offset`.
  - Preview creates nothing. It names every problem per row, flags overlapping slots and possible
    duplicates, and records a content hash.
  - Commit takes a durable idempotency key and is all-or-nothing. Under the client lock it re-checks
    expiry, content, membership and role, policy, client zone, rules, destination, assets, existing
    rows and elapsed time. A replay returns the original receipt.
  - The batch and its per-row records survive restarts. The error export makes formula-like cells safe.
- **Migration `0004_scheduling_imports`**: additive, with no backfill (`0001`–`0003` unchanged).
- **Cleanup** keeps assets that an open, unexpired import preview refers to (T4-19).
- **Web**:
  - The draft page has a scheduling panel.
  - `/schedule`: a month list with filters, counts, pagination and approve.
  - `/imports`: a wizard (template, bounded-concurrency per-file uploads through the real media
    pipeline, preview table, re-preview, a confirmation, one commit, a receipt).
  - Recovery reuses the original key after a lost response, and switching client clears the wizard.
  - "Simulation only · publishing disabled" appears in the header and on every scheduling surface.
  - There is no calendar view; it comes in Prompt 7.
- **Test watchdog** (`tests/support/hangwatch.py`, installed from `conftest.py`):
  - Per-test and whole-suite limits: `FLIPOS_TEST_TIMEOUT`, `FLIPOS_SUITE_TIMEOUT`.
  - Before interrupting, it writes sanitized stacks, a PostgreSQL wait/lock summary and the container
    state to `.test-diagnostics/`, then exits 124.
  - It is a diagnostic, **not a fix** for the Prompt 3 hang.

### Changed files

Created:

- `apps/api/src/flipos_instagram/scheduling/`: `__init__.py`, `clock.py`, `timeresolve.py`,
  `validate.py`, `eligibility.py`, `service.py`, `csvio.py`, `imports.py`
- `apps/api/src/flipos_instagram/api/`: `scheduling.py`, `imports.py`
- `apps/api/migrations/versions/0004_scheduling_imports.py`
- `apps/api/tests/`: `support/hangwatch.py`, `support/schedflow.py`, `support/month_fixtures.py`,
  `unit/test_hangwatch.py`, `unit/test_scheduling_units.py`, `integration/test_scheduling.py`,
  `integration/test_imports.py`
- `apps/web/`: `lib/schedule.ts`, `lib/schedule.test.ts`, `components/SchedulePanel.tsx`,
  `app/schedule/page.tsx`, `app/imports/page.tsx`, `e2e/schedule-ui.e2e.mjs`
- `scripts/e2e-schedule.sh`, `scripts/e2e-flows.sh`, `docs/instagram/scheduling.md`

Modified:

- `apps/api/src/flipos_instagram/`:
  - core: `settings.py` (`SCHEDULE_*`, `IMPORT_*`), `models.py`, `schemas.py`, `errors.py`, `states.py`,
    `main.py` (two routers);
  - `services/drafts.py`: transitions take the client lock, re-validate on re-entry and bump `generation`;
    approve delegates to scheduling;
  - `media/cleanup.py`: preview references.
- `apps/api/tests/`: `conftest.py` (watchdog), `integration/test_migrations_and_seed.py` (head `0004`,
  T4-17 test)
- `apps/web/`: `lib/api.ts`, `components/AppShell.tsx` (badge, nav, client switch),
  `app/drafts/[id]/page.tsx`
- Root: `compose.e2e.yaml` (`meta-sim` without host ports), `.gitignore` (`.test-diagnostics/`),
  `README.md`
- `docs/instagram/`: `progress.md` (this record), `decisions.md` (appended)

Local, git-ignored: `backups/dev-pre-0004-20261219T192958Z.dump`. `.env` was not changed. The dev DB
was migrated `0003 → 0004`. Nothing was pruned, reset or removed except the isolated `flipos-e2e`
stack's own containers and volumes, which each e2e script removes when it finishes.

### Commands actually run and results

| # | Command | Actual result |
|---|---|---|
| 1 | Watchdog self-test `tests/unit/test_hangwatch.py`; the opt-in live demonstration with `FLIPOS_HANGWATCH_DEMO=1 FLIPOS_TEST_TIMEOUT=5 FLIPOS_KILL_GRACE=5` | Diagnostics written (stacks, pg locks, containers), then exit 124. The demo test is skipped in normal runs, which is the 1 skip |
| 2 | Focused runs during the work: `pytest tests/integration/test_scheduling.py`, `test_imports.py`, `unit/test_scheduling_units.py`, the regression subset (`test_drafts`, `test_tenancy_and_roles`, migrations, units) | 10 passed; 12, then 16 passed with the units after the content-hash change; 78 passed and 1 skipped (regression subset); migrations 9/9 |
| 3 | Full suite, mid-phase: `docker compose run --rm --no-deps -T api sh -c "FLIPOS_TEST_TIMEOUT=180 FLIPOS_SUITE_TIMEOUT=1500 pytest -p no:cacheprovider -o addopts='' -q"` | **199 passed, 1 skipped, 343 s**, no watchdog trip. Ran before the last three test changes; see command 11 |
| 4 | Ruff: `ruff check src tests migrations devtools` | Clean after fixes (B008, I001, SIM105, F401, RUF059, RUF001) |
| 5 | Web: `npm run typecheck`, `npx vitest run` | typecheck clean; **20 passed (4 files)** |
| 6 | `scripts/e2e-schedule.sh` (T4-18: isolated `flipos-e2e`, sim profile, no host ports) | **PASS on its first run**, details below |
| 7 | Dev target check before migrating: `docker compose run --rm --no-deps -T migrate flipos check-config` | `host=db port=5432 db=flipos user=flipos`, mode `disabled`, live publishing off, alembic `0003` |
| 8 | Private backup `pg_dump -Fc` → `backups/dev-pre-0004-20261219T192958Z.dump` | 79,981 bytes, 17 TABLE DATA entries, git-ignored. `chmod 600` has no real effect on NTFS |
| 9 | `docker compose run --rm -T migrate`, then compare | `0004`. Counts before = after (posts 5, revisions 9, audit 21, connections 3, users 1, clients 2, memberships 2, credentials 0, assets 0). The 5 drafts are identical to the Prompt 3 baseline. 0 posts backfilled. API healthy |
| 10 | `scripts/e2e-flows.sh` (Prompt 1 drafts and Prompt 2 connect flows, moved to an isolated sim stack), then `scripts/e2e-media.sh` | **E2E FLOWS PASS**: stale-tab conflict, PASS T2-13 12 steps, restart keeps the draft. **E2E MEDIA PASS**: route check, demo, the **30 MB PUT through the web origin**, restart check, 0 capabilities in logs. 0 `flipos-e2e` containers or volumes remain |
| 11 | Final full suite and Ruff: `docker compose run --rm --no-deps -T -e FLIPOS_TEST_TIMEOUT=180 -e FLIPOS_SUITE_TIMEOUT=1500 api sh -c "pytest -p no:cacheprovider -o addopts='' -q -rs; ruff check src tests migrations devtools"` | **200 passed, 1 skipped** (`test_hangwatch.py:52`, the opt-in demonstration), 1 warning (Starlette TestClient deprecation), **440 s**, pytest exit 0, no watchdog trip. It was slower than command 3 because the web build ran at the same time. Ruff: **All checks passed** |
| 12 | Final web: `docker compose run --rm --no-deps -T web sh -c "npm run typecheck && npx vitest run && npx next build"` | typecheck clean; **20 passed (4 files)**; "Compiled successfully"; routes `/drafts`, `/imports`, `/login`, `/schedule`, `/settings/instagram` (static), `/drafts/[id]` (dynamic); exit 0 |
| 13 | Byte scan for CR in every changed text file; `bash -n` on the two new scripts | 0 CR bytes; both OK |
| 14 | Dev route check: `curl` to `/drafts`, `/schedule`, `/imports`, `/login` on `127.0.0.1:3000` | **First attempt: `/schedule` and `/imports` returned 404** (failure 5); `/drafts` and `/login` returned 200. After `docker compose restart web`: all 200, plus `/settings/instagram` 200; `/api/auth/session` and an unauthenticated schedule listing returned 401 |
| 15 | End state of the dev stack: `docker compose ps`, `flipos check-config`, `/health/ready`, counts and the drafts compared with the snapshots | api and db healthy; media-worker and web running; `mode=disabled`, `live_publishing=False`, `backend=local status=ok`; ready 200; alembic `0004`. Counts identical to the post-migration snapshot (posts 5, revisions 9, audit 21, connections 3). **The 5 drafts are byte-identical to the Prompt 3 final snapshot**, all `DRAFT`. 0 `flipos_test_*` databases; 0 `api-run` or `flipos-e2e` containers |

T4-18 run (command 6), as printed:

- **Routes:** `/drafts`, `/schedule`, `/imports` and `/login` returned 200; the API paths returned 401.
- **Demo (12 steps):**
  1. Connect Acme to `@acme_roastery_sim`.
  2. Upload 7 files through the real pipeline.
  3. First preview: "31 rows · 30 to schedule · 1 with errors · posts created so far: 0".
  4. Correct the CSV and preview again.
  5. Confirm once.
  6. The commit response is dropped; the page reloads and recovers the receipt with the original key.
  7. First run: "31 created".
  8. Retry: "0 created, 31 unchanged".
  9. Changed-payload variant: "1 with errors, 30 unchanged".
  10. Carousel order kept.
  11. Reschedule one post.
  12. Cancel another.
- **After a full stack restart (3 check steps):**
  - The receipt, 31 records and order were unchanged.
  - Counts: PENDING 30, CANCELLED 1.
- **Simulator log:** it saw only `/dialog/oauth`, `/dialog/oauth/decide`, `/oauth/token`,
  `/sim-graph/me/accounts` and `/sim-graph/accounts/…`. There were **no media or publish requests**.
- **Logs:** 0 credential matches.
- **Teardown:** the isolated stack was removed.

### Acceptance-case ledger (Prompt 4)

Test paths are under `apps/api/tests/`. "Pass" means the test ran and passed against real PostgreSQL
with `scheduling.clock` frozen at 2026-12-20 12:00Z where time matters. It says nothing about Meta.

| Case | Status | Evidence and scope |
|---|---|---|
| T4-01 · P0 31 rows, one missing file | **Pass** (API and browser) | `integration/test_imports.py::test_t4_01_missing_file_is_named_and_nothing_is_scheduled`; command 6 |
| T4-02 · P0 carousel order among 31 | **Pass** (API and browser) | `::test_t4_02_31_posts_with_carousel_order_preserved`; command 6 |
| T4-03 · P0 lost response, retry, re-import | **Pass** (API and browser) | `::test_t4_03_lost_response_retry_and_reimport_create_no_duplicates` (also: identical re-uploaded files count as unchanged); command 6 (dropped commit response recovered) |
| T4-04 · P0 stale commit | **Pass** | `::test_t4_04_stale_commit_is_rejected_atomically` |
| T4-05 · P0 2027-03-28 01:30 London does not exist | **Pass** | `integration/test_scheduling.py::test_nonexistent_london_time_is_rejected_and_nothing_changes`; `unit/test_scheduling_units.py::test_time_rules` |
| T4-06 · P0 2027-10-31 01:30 London ambiguous | **Pass** | `::test_ambiguous_london_time_needs_an_offset_and_each_offset_is_a_different_instant` (+01:00 → 00:30Z, +00:00 → 01:30Z) |
| T4-07 · P0 2027-01-01 00:15 Kolkata | **Pass** | `::test_schedule_resolves_kolkata_new_year_and_lists_it_by_month_without_moving_it` (2026-12-31 18:45Z, listed in January in Kolkata) |
| T4-08 · P0 approved post edited or reordered | **Pass** | `::test_approval_flow_and_edit_or_reorder_resets_approval_and_old_tasks`; `unit/…::test_eligibility_predicate_rejects_every_stale_or_unsafe_task` |
| T4-09 · P1 quoted multi-line Unicode caption | **Pass** | `test_imports.py::test_t4_09_quoted_multiline_unicode_caption_round_trips`; `unit/…::test_csv_reader_is_strict_and_unicode_safe` |
| T4-10 · P1 identical names, malformed CSV, formulas | **Pass** | `::test_t4_10_identical_names_malformed_csv_formulas_paths_and_safe_exports`; `unit/…::test_csv_writer_neutralises_formulas` |
| T4-11 · P1 leap day, invalid offset, zone change, overlap | **Pass** | `test_scheduling.py::test_invalid_dates_offsets_zones_leap_day_and_zone_change`; `test_imports.py::test_t4_11_overlapping_slots_and_dst_rows_in_one_file` |
| T4-12 · P0 Birch probes Acme's import, membership lost mid-review | **Pass** | `::test_t4_12_other_tenant_and_roles_learn_nothing`, `::test_every_prompt4_route_needs_a_session_and_csrf` (built from the OpenAPI document); `test_scheduling.py::test_scheduling_authorization_and_tenancy` |
| T4-13 · P0 concurrent commits, failure at row 30 | **Pass** | `::test_t4_13_concurrent_commits_converge_and_a_failure_at_row_30_leaves_nothing` (a trigger forces the failure; 0 partial rows) |
| T4-14 · P0 disconnect or reconnect between preview and commit | **Pass** | `::test_t4_14_disconnect_or_reconnect_between_preview_and_commit_requires_new_review`; `test_scheduling.py::test_destination_must_be_the_confirmed_simulated_account` |
| T4-15 · P0 replay after cancel, edit or expiry | **Pass** | `::test_t4_15_replays_cannot_recreate_cancelled_or_overwrite_edited_and_receipt_survives_restart` |
| T4-16 · P0 unauthorized or late approval, edit vs approve race | **Pass** | `test_scheduling.py::test_approval_after_due_time_fails_and_concurrent_edit_vs_approve_leaves_one_version`, `::test_scheduling_authorization_and_tenancy` |
| T4-17 · P0 clean install, seeded 0003 upgrade, repeat | **Pass** (test and dev DB) | `integration/test_migrations_and_seed.py::test_seeded_0003_database_upgrades_to_0004_without_losing_data`, `::test_blank_database_upgrade_matches_models_and_second_upgrade_preserves_rows`; commands 7–9 |
| T4-18 · P0 full demo in Playwright | **Pass** (first run) | `apps/web/e2e/schedule-ui.e2e.mjs` via `scripts/e2e-schedule.sh`; command 6 |
| T4-19 · P1 cleanup races preview and commit; oversized imports | **Pass** | `::test_t4_19_cleanup_respects_open_reviews_and_oversized_imports_are_refused` |

Also covered: `::test_edit_of_a_saved_schedule_without_review_bumps_generation_and_cannot_break_it` and
`::test_reschedule_and_cancel_keep_history`.

Earlier cases updated by this phase:

| Case | Update |
|---|---|
| T1-01 | **Still open.** There was no fresh-checkout, cold-cache walkthrough, and the Docker cache was not cleared |
| T1-05 | **Closed.** All import authorization variants pass: T4-12 (preview, commit, results, receipt lookup, error export and approval, from another client and from each role, plus membership lost mid-review), and every Prompt 4 route needs a session and CSRF (`::test_every_prompt4_route_needs_a_session_and_csrf`). Posts, media and connections were already covered |
| T1-11 | **0004 covered** by T4-17; the head hook now expects `0004` |
| T2-13 | Rerun on an isolated stack: PASS, 12 steps (command 10) |
| T3-07 | Unchanged scope: upload expiry is still tested by **moving the clock** (an expired capability), which is not the same as an **interrupted transfer**. The browser cancels a 30 MB PUT mid-way (command 10); a transfer cut at 90% and then resumed has not been run |
| T3-17 | Rerun: PASS (command 10) |

### Failures, skipped checks and known limits

1. **The Prompt 3 two-hour hang was not reproduced, and its cause is still unknown.** The watchdog is
   now always on, so a recurrence leaves stacks and lock data in `.test-diagnostics/` and exits 124.
   That is a diagnostic, not a fix. No run was repeated to hide a failure.
2. **Design fix found by testing:** the preview content hash first used asset ids, so re-uploading the
   same files marked rows `existing_changed`. It now uses the ordered media SHA-256 digests, and
   T4-03 checks the re-upload case.
3. Test bug fixed: two references to the same identity-mapped ORM object made a generation comparison
   meaningless. Values are now captured before the edit.
4. **The dev API was unhealthy for a while.** Readiness expects head `0004` and the dev DB was still at
   `0003`. It recovered after the backed-up migration (commands 7–9). The README notes this.
5. **The dev web server returned 404 for the new `/schedule` and `/imports` pages.** It had been running
   for 5 hours and did not register the new route folders, even with `WATCHPACK_POLLING`. This is the
   same class of problem as the Prompt 2 command 13 failure. `docker compose restart web` fixed it
   (command 14). The production build and the isolated stacks always listed both routes.
6. `scripts/e2e-ui.sh` and `scripts/e2e-connect.sh` run against the **dev** stack and would create
   drafts and connections there. They were not run. The same flows ran isolated through
   `scripts/e2e-flows.sh`.
7. Not run or not verified:
   - any dispatch or publishing (out of scope);
   - live Meta (OAuth or Graph);
   - live R2 and a provider-side media fetch;
   - a transfer interrupted at 90% (see T3-07);
   - a fresh-checkout cold-cache walkthrough (T1-01).
8. Known limits ([scheduling.md § Known limits](scheduling.md#known-limits)):
   - a preview lasts `IMPORT_PREVIEW_TTL_MINUTES`;
   - one open preview per user and client;
   - an import caps rows, bytes and field lengths;
   - rate limits are in memory;
   - the schedule is a list, not a calendar.

### Demo commands

```bash
INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d   # opt in for this run
# http://localhost:3000 → sign in → Acme → Instagram → Connect simulated account → Avery → @acme_roastery_sim
# → Import month → download template → choose the month CSV + media (uploaded one by one)
# → Preview: 31 rows, 1 with errors (missing file), 0 created → fix the CSV → Preview again
# → tick the confirmation → Confirm import once → receipt: 31 created
# → Schedule: 31 in the month, carousel order kept → import again: 0 created, 31 unchanged
# → docker compose restart → still 31 → open one: Reschedule; open another: Cancel
docker compose --profile sim stop meta-sim && docker compose up -d     # back to disabled
./scripts/e2e-schedule.sh                                              # the same demo, automated and isolated
```

### Readiness

- **Local: ready.** Scheduling records, the monthly import, idempotency, recovery and the eligibility
  predicate work against PostgreSQL, the real media pipeline and the simulator. Commands are listed above.
- **Live: not ready, and not attempted.** Prompt 5 needs:
  - a dispatcher that calls `scheduling/eligibility.py`;
  - a Meta app with reviewed permissions and a real Business account;
  - live credentials kept outside the repo;
  - R2, or another public media host, that Meta can fetch from;
  - a deliberate decision to change `LIVE_PUBLISHING_ENABLED`, which still refuses to start when true.

---

## Prompt 3 record (2026-12-19)

Same machine and approach: Windows 11 host, Docker Desktop (WSL2 engine), every tool in a container.
Not a git repository, so there is no diff or commit. Operator guide: [media.md](media.md). Decisions:
[decisions.md § Prompt 3](decisions.md#prompt-3-decisions-2026-12-19).

### Differences from the Prompt 2 handoff

- The Prompt 1 placeholder route `GET /api/clients/{id}/assets/{asset_id}` in `api/clients.py` was
  replaced by `api/media.py` (metadata plus a byte preview with Range). Same path, same 404 for
  foreign or unknown ids.
- `upload_assets` rows from Prompt 1 (no verified metadata) are kept and get `status='READY'` from
  the default, but they cannot be attached (`asset_not_ready`): only verified assets can.
- A user request added during this phase: **a declared PNG is converted to JPEG**, visibly
  (`converted_from: image/png`, notes `converted_png_to_jpeg` and, if it had alpha,
  `transparency_flattened_white`, and a "Converted from PNG" badge). A PNG named or declared as JPEG
  is **not** converted. It is rejected as `type_mismatch` with a remedy ("rename it to .png, it will be
  converted to JPEG"), as the demo requires.
- The PUT capability travels in the headers `X-Upload-Expires` and `X-Upload-Signature`, not in the URL
  (see failure 1). Local delivery GET links stay query-signed because a provider fetch needs a plain URL.

### What exists now

- **API** (`flipos_instagram/media/`): profiles `local-demo-v1` / validator `verify-v1`, content
  sniffing by bytes, signed single-object PUT, quota and open-upload limits under a per-client
  advisory lock, completion → snapshot → job, a sandboxed worker (Pillow, ffprobe/ffmpeg with
  `setrlimit`, wall-clock timeout, process-group kill, argument arrays only, single-threaded decode),
  draft attachment with format and ordered items in immutable revisions, a delivery grant and check
  (fake fetcher in tests), cleanup (dry run by default), and stubbed R2 storage.
- **Migration `0003_media_uploads`** (additive; `0001`/`0002` unchanged).
- **Compose**: a `media-worker` service (read-only root, `cap_drop: ALL`, no-new-privileges,
  1.5 GiB, 1.5 CPU, 128 pids, internal `backend` network only, tmpfs `/tmp`) and a `flipos_media`
  volume. The api mounts the same volume. `compose.e2e.yaml` removes host ports for the isolated stack.
- **CLI**: `media-worker`, `media-cleanup [--apply] [--scope …] [--client …] [--grace-hours]
  [--retention-days]`. `check-config` reports the storage status and limits.
- **Web**: `MediaPanel` on the draft page. It has a format select, drop zone and file input. Each item
  shows its phase and real progress ("Uploading n%", capped at 99% until verification), then "Checking
  the file…", then "Verified". It also has the converted badge, errors with remedies, ↑/↓ reorder with
  labels, Cancel/Retry/Remove, an aria-live status and a stale-response guard. The draft list shows a
  media count.

### Changed files

Created:

- `apps/api/src/flipos_instagram/media/`: `__init__.py`, `attach.py`, `cleanup.py`, `clock.py`,
  `delivery.py`, `messages.py`, `probe.py`, `profiles.py`, `signing.py`, `storage.py`, `uploads.py`,
  `worker.py`
- `apps/api/src/flipos_instagram/api/media.py`
- `apps/api/migrations/versions/0003_media_uploads.py`
- `apps/api/tests/`: `support/media_fixtures.py`, `support/mediaflow.py`,
  `integration/test_media_flow.py`, `integration/test_media_drafts.py`,
  `integration/test_media_concurrency.py`, `integration/test_media_delivery_and_logs.py`,
  `unit/test_media_units.py`, `fixtures/media-capabilities.json`
- `apps/web/`: `lib/media.ts`, `lib/media.test.ts`, `lib/fixtures/media-capabilities.json`,
  `components/MediaPanel.tsx`, `e2e/media-ui.e2e.mjs`
- `scripts/e2e-media.sh`, `compose.e2e.yaml`, `docs/instagram/media.md`

Modified:

- `apps/api/`: `Dockerfile.dev` (ffmpeg), `pyproject.toml` (`pillow>=11`, `boto3>=1.35`), `uv.lock`
  (pillow 13.0.0, boto3 1.45.5 and their dependencies)
- `apps/api/src/flipos_instagram/`: `settings.py`, `models.py`, `schemas.py`, `errors.py`,
  `logredact.py` (signature, expiry and `X-Amz-*` params; `flipos.media`, botocore, boto3 and urllib3
  loggers), `main.py` (routers; CORS adds PUT and the two capability headers), `cli.py`,
  `services/drafts.py`, `api/drafts.py`, `api/clients.py` (old asset route removed)
- `apps/api/tests/`: `conftest.py` (temporary media root, scratch dir, random signing key, R2 variables
  removed), `integration/test_migrations_and_seed.py` (head `0003`, new T3-10 test)
- `apps/web/`: `lib/api.ts`, `app/drafts/[id]/page.tsx`, `app/drafts/page.tsx`, `next.config.ts`
  (`experimental.proxyClientMaxBodySize` 101 MiB; media content and delivery paths kept out of the
  request log)
- Root: `compose.yaml`, `.env.example` (media and R2 placeholders), `.gitignore` (`backups/`,
  `*.dump`), `scripts/bootstrap-env.sh` (adds `MEDIA_SIGNING_KEY` and `STORAGE_BACKEND` only if
  missing), `README.md`
- `docs/instagram/`: `progress.md` (this record), `decisions.md` (appended)

Local, git-ignored: `.env` gained 2 keys from bootstrap (`MEDIA_SIGNING_KEY`, `STORAGE_BACKEND=local`).
It now has 19 keys and 0 CR bytes; no existing value was changed. Docker: rebuilt
`flipos-instagram-{api,migrate}` images; new container `media-worker`; new volume
`flipos-instagram_flipos_media`; new internal network `backend`. The db container was recreated to join
`backend`, and its volume was kept. Nothing was pruned, reset or removed except the isolated
`flipos-e2e` stack's own containers and volumes, which the e2e script removes when it finishes.

### Commands actually run and results

| # | Command | Actual result |
|---|---|---|
| 1 | Dev target check before migrating: `docker compose run --rm --no-deps -T migrate flipos check-config` | `host=db port=5432 db=flipos user=flipos`; alembic `0002` |
| 2 | Private backup: `docker compose exec -T db sh -c 'pg_dump … -Fc'` to a scratch file outside the repo | 65,806 bytes, mode 600 |
| 3 | `scripts/bootstrap-env.sh`, then `docker compose up -d --build` | added ×2, kept the rest; migrate `0002 → 0003`, exit 0; api healthy; media-worker up; check-config `media storage ok` |
| 4 | Draft comparison (id, client, revision, current text) against the pre-migration snapshot | **identical** (5 drafts) after migrating, and again at the end of the phase |
| 5 | Worker sandbox inspection (`docker inspect`, `docker compose exec media-worker …`) | read-only root, `CapDrop ALL`, no-new-privileges, 1.5 GiB memory, 128 pids, `backend` network only; DNS/connect to 1.1.1.1 fails; `db` reachable; `/app` and `/etc` read-only; `/tmp` writable |
| 6 | API tests (final): `docker compose run --rm --no-deps -T api pytest -p no:cacheprovider -o addopts='' -q` | see command 15 |
| 7 | Ruff: `docker compose run --rm --no-deps -T api ruff check src tests migrations devtools` | **All checks passed** (findings fixed on the way: RUF100, SIM105, SIM115, SIM108, RUF046, RUF059, I001) |
| 8 | Web (final): `npm run typecheck`, `npx vitest run`, `npx next build` in the web image | typecheck clean; **15 passed (3 files)**; "Compiled successfully"; routes `/drafts` (static), `/drafts/[id]` (dynamic), `/login`, `/settings/instagram` |
| 9 | `scripts/e2e-media.sh` run 1 (isolated `flipos-e2e` stack) | **FAIL at step "30 MB video PUT through the web origin"**, HTTP 500 (see failure 1). All steps before it passed |
| 10 | `scripts/e2e-media.sh` run 2 | **PASS T3-17**: route check first (`/drafts` 200, `/login` 200, `/api/auth/session` 401, content GET 405; **no 404**), then the full demo, restart, persistence check and log scan; isolated stack removed |
| 11 | Sim regression in its own profile: `INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d`, `scripts/e2e-connect.sh` | routes 200; **PASS T2-13, 12 steps**; log scan of 102 lines: 0 unredacted `code=`/`state=` |
| 12 | `docker compose --profile sim stop meta-sim && docker compose up -d` | mode back to `disabled`; media storage ok; dev drafts identical; simulated row `DISCONNECTED`; 0 credentials |
| 13 | Prompt 1 browser regression `scripts/e2e-ui.sh` on an isolated stack | PASS: stale-tab conflict, reload shows the winner, restart keeps the caption-only draft; isolated volumes removed (0 remain) |
| 14 | Flake hunt: the video verification test looped in the container | 1 failure in 15 before the fix (see failure 2); 40/40 after |
| 15 | Final full suite after the last test additions | **171 passed**, 1 warning (the Starlette TestClient deprecation), 177 s; Ruff clean. Earlier full runs in this phase: 168 passed (166 s), then 170 passed (147 s) before the last gap tests were added |
| 16 | Cleanup check after the test runs | 0 `flipos_test_*` databases, 0 leftover `api-run` containers |
| 17 | Byte scan for CR in every changed text file (including `.env`); `bash -n` on every `scripts/*.sh` in WSL Ubuntu | 0 CR bytes; all 6 scripts OK |

### Acceptance-case ledger (Prompt 3)

API test paths are under `apps/api/tests/`. "Pass" means the test ran and passed against real
PostgreSQL, the real worker code and real Pillow/ffmpeg on synthetic media made in the container.
It proves nothing about R2 or Meta.

| Case | Status | Evidence and scope |
|---|---|---|
| T3-01 · P0 renamed PNG; small declared upload with excess bytes | **Pass** (API and browser) | `integration/test_media_flow.py::test_renamed_png_is_rejected_with_useful_error_and_draft_intact`, `::test_capability_put_is_narrow` (one extra byte → 413), `unit/test_media_units.py::test_sniff_uses_bytes_not_names`, `::test_png_named_as_jpeg_message_explains_the_conversion`; command 10 |
| T3-02 · P0 zero-byte, truncated video, unsafe dimensions, probe timeout; worker stays usable | **Pass** | `test_media_flow.py::test_boundary_images`, `::test_videos_verify_including_rotation_and_integrity_failure`, `::test_probe_timeout_rejects_safely_and_the_worker_stays_usable`, `unit/…::test_probe_resource_limit_is_not_bad_media`; sandbox limits inspected on the dev stack (command 5) |
| T3-03 · P0 upload URL reused after validation | **Pass** | `::test_capability_put_is_narrow` (late PUT → 409 `upload_not_open`; asset SHA-256 still the accepted bytes) |
| T3-04 · P0 another client's key or a remote URL | **Pass** | `test_media_drafts.py::test_cross_client_media_is_invisible`: a foreign asset id answers exactly like an unknown one (`asset_unavailable`). A URL, a storage key or a path is refused with 422, and the network guard recorded no lookup. No API accepts a URL as media |
| T3-05 · P0 fresh delivery access at preparation | **Pass, local and fake fetcher only; live unverified** | `test_media_delivery_and_logs.py::test_delivery_grant_is_fresh_and_serves_the_verified_bytes` |
| T3-06 · P0 provider cannot fetch, or gets HTML | **Pass, fake fetcher only; live unverified** | `::test_delivery_failures_stop_before_publishing` (unreachable, 404, 403, redirect, HTML, wrong content type, changed bytes, Range ignored: each a named error with a remedy). No publish step exists yet; the check is what Prompt 5 must call |
| T3-07 · P1 PUT expires mid-way; completion sent twice | **Pass, with a scoped expiry** | Expiry is simulated by moving the clock forward (`::test_capability_put_is_narrow` → 403 `upload_expired`); a transfer actually cut at 90% was **not** run. `::test_incomplete_transfer_reports_received_bytes_and_retry_issues_new_generation`; `test_media_concurrency.py::test_concurrent_completions_and_worker_crash_yield_one_asset` (one snapshot, one asset). Browser: a 30 MB PUT was cancelled mid-transfer (command 10) |
| T3-08 · P1 two posts share an asset, one is cancelled | **Pass** | `test_media_concurrency.py::test_shared_asset_survives_when_one_of_two_posts_is_cancelled`, `::test_cleanup_dry_run_changes_nothing_then_apply_purges_orphans` |
| T3-09 · P1 boundaries and off-by-one; server and UI agree, including rotated vertical video | **Pass** | `unit/…::test_feed_image_boundaries`, `::test_reel_rejections_name_the_rule`, `::test_reel_boundaries_accept`, `::test_composition_states_and_limits`, `::test_web_capabilities_fixture_matches_the_server`; `apps/web/lib/media.test.ts` checks the client against the same fixture; rotated video and EXIF orientation in `test_media_flow.py` |
| T3-10 · P0 seeded 0002 → head, repeat, clean install | **Pass** (test and on the dev DB) | `test_migrations_and_seed.py::test_seeded_0002_database_upgrades_to_0003_without_losing_data` (5 drafts, memberships, revisions, captions, simulated connection, credential, attempt, legacy asset and item; upgrade twice; rollback and forward), `::test_blank_database_upgrade_matches_models_and_second_upgrade_preserves_rows`; commands 1–4 |
| T3-11 · P0 foreign status, completion, attach, preview, range; permissions rechecked after issue | **Pass** (API and browser) | `test_media_drafts.py::test_cross_client_media_is_invisible`, `::test_permissions_are_rechecked_after_issue_and_before_attach`; command 10 (Birch: Acme preview 404, metadata 404, attach 422) |
| T3-12 · P0 two completions plus a worker crash; stale worker | **Pass** | `test_media_concurrency.py::test_concurrent_completions_and_worker_crash_yield_one_asset`, `::test_stale_png_conversion_does_not_promote_an_orphan`, `::test_temporary_failures_retry_then_fail_without_calling_media_invalid` |
| T3-13 · P0 idempotent create with ordered assets | **Pass** | `test_media_drafts.py::test_idempotent_create_includes_format_and_asset_order` |
| T3-14 · P0 quota races, release once, storage full | **Pass** | `test_media_concurrency.py::test_quota_is_reserved_atomically_and_released_exactly_once`, `::test_open_upload_limit_and_upload_rate_limit`, `::test_storage_full_keeps_draft_and_upload_retryable` |
| T3-15 · P0 client switch during a slow upload | **Pass** (API and web unit) | `test_media_drafts.py::test_client_switch_during_slow_upload`; `apps/web/lib/media.test.ts` "StaleGuard discards late responses" |
| T3-16 · P0 credential-like fixture absent from logs and UI errors | **Pass** (tests and live log scans) | `test_media_delivery_and_logs.py::test_real_access_log_lines_exist_and_exclude_capabilities_and_secrets` (real uvicorn and its formatter), `unit/…::test_redaction_covers_media_capabilities_and_presigned_urls`, `::test_r2_copy_is_bounded_and_errors_do_not_leak`; the e2e log scan found 0 capabilities (command 10), after run 1 found a leak (failure 1) |
| T3-17 · P0 full demo in containerized Playwright | **Pass** (run 2; run 1 failed, recorded) | `apps/web/e2e/media-ui.e2e.mjs` via `scripts/e2e-media.sh`; commands 9–10 |
| T3-18 · P1 cleanup races an attachment | **Pass** | `test_media_concurrency.py::test_cleanup_waits_for_a_concurrent_attach_and_keeps_the_asset` |
| T3-19 · P1 R2 misconfigured or missing; contract tests | **Pass, stubbed R2 only (botocore Stubber, no network)** | `unit/…::test_r2_presigned_put_is_narrow_and_time_limited`, `::test_r2_presign_refuses_unsafe_keys`, `::test_r2_misconfiguration_fails_closed_without_local_fallback`, `test_media_delivery_and_logs.py::test_r2_misconfiguration_is_reported_and_drafts_still_work`, `::test_missing_signing_key_fails_closed`. Real R2 **not verified** |

Earlier cases updated by this phase:

| Case | Update |
|---|---|
| T1-01 | **Still open.** No fresh-checkout, cold-cache walkthrough; the Docker cache was not cleared |
| T1-05 | **Media endpoints now covered** (uploads, assets, previews, ranges, attach: T3-11). Bulk import moves to Prompt 4 |
| T1-08 | **Closed.** Caption half: `test_drafts.py::test_same_key_different_payload_is_409_and_original_preserved` and the two-tab test; asset half: `test_media_drafts.py::test_concurrent_media_edits_one_wins` (one 200, one 409) |
| T1-10 | **Rechecked with real foreign asset ids and duplicate positions**: foreign ids are refused as `asset_unavailable` and duplicates as `duplicate_asset`, with nothing written (`::test_cross_client_media_is_invisible`); the DB-level composite FKs still hold (`test_db_constraints.py`) |
| T1-11 | **0003 covered** by T3-10; the head hook now expects `0003` |
| T2-13 | Its first-run failure (Prompt 2 command 13, a 404 from a stale dev server) stays on record. Rerun this phase: PASS (command 11) |

### Failures, skipped checks and known limits

1. **e2e run 1 failed at the 30 MB PUT, and the logs leaked a capability.** Next's proxy caps request
   bodies at 10 MB by default, so the PUT got a 500. The Next dev server then logged its "Request body
   exceeded" and "Failed to proxy" lines **with the full URL including `sig=`**. Fixes:
   `proxyClientMaxBodySize` raised to 101 MiB; the PUT capability moved into headers (the server now
   refuses a query-string capability); the e2e script scans all logs for capabilities. The leaked
   value was a signature for a synthetic upload in the isolated stack, which was destroyed with it.
2. **Intermittent `video_corrupt` on a valid video.** It failed 1 run in 15: ffmpeg started 12 decoder
   threads and hit "Cannot allocate memory" under the 1 GiB address-space limit. Fixed with
   single-threaded decoding (`-threads 1 -filter_threads 1`). Resource-limit failures (negative
   return code, ENOMEM/EAGAIN/EMFILE) are now treated as temporary, never as bad media. After the fix:
   40/40.
3. **One full test run hung for about 2 hours**, launched with `-o addopts=''` and without a timeout.
   Samples during the hang showed a worker lease `SELECT … FOR UPDATE` active and sessions "idle in
   transaction". It was stopped; two leftover `flipos_test_*` databases were dropped. **The cause was
   not identified.** Three later full runs with `faulthandler_timeout` set and `timeout` around them
   finished in 2.5–3 minutes with no dump. Run the suite with a `timeout` wrapper as a precaution.
4. Test expectations corrected during the work: incomplete composition reports in `notes`, not
   `issues`; the real code is `aspect_ratio_too_wide`; `kept_referenced` lists only assets that become
   referenced during the locked recheck.
5. **Gaps found when the ledger was checked against the brief, then filled**: there were no tests for
   the T3-02 probe timeout, the T3-04 remote URL, the T3-08 shared asset with a cancelled post, or the
   T3-11 membership loss after issue. The four were added (commands 15–16).
6. Not run: a transfer actually interrupted at 90% (T3-07 uses a moved clock); live R2; any provider
   fetch; a fresh-checkout cold-cache walkthrough (T1-01).
7. Known limits: HEIC/WebP/GIF refused, not converted; no thumbnails or posters; previews of large
   videos stream through the API; rate limits are in memory per process; local delivery links are
   query-signed, so Next's own proxy error lines could print one (none is used yet). See
   [media.md § Known limitations](media.md#known-limitations).

### Demo commands

```bash
docker compose up -d --build                  # applies 0003, starts media-worker
docker compose exec api flipos seed-dev       # idempotent
# http://localhost:3000 → sign in → Acme → New draft → save → open it → Format "Carousel"
# → drop a JPEG and a short MP4 (Uploading n% → Checking the file… → Verified) → ↑/↓ → Save changes
# → reload; docker compose restart; reopen → switch to Birch: Acme assets are not found there
# → drop a PNG renamed to .jpg: a clear error, draft unchanged; a real .png is converted to JPEG
scripts/e2e-media.sh                          # the same demo, automated, on an isolated stack
docker compose exec api flipos media-cleanup  # dry run
```

### Next prerequisite

Prompt 4 (calendar, bulk import, approval) can start locally. Live media delivery needs, from the app
owner, an R2 bucket, scoped keys and a public or presigned delivery host. Then a provider-side fetch
must be tested against it. None of that is needed for local work.

---

## Prompt 2 record (2026-12-19)

Same machine and approach as Prompt 1: Windows 11 host, Docker Desktop (WSL2 engine), all Python,
Node and Playwright work in Linux containers, scripts syntax-checked inside WSL Ubuntu. The folder is
not a git repository, so there is no diff or commit. Design and operator reference:
[connections.md](connections.md). Decisions: [decisions.md § Prompt 2](decisions.md#prompt-2-decisions-2026-12-19).

### Differences from the Prompt 1 handoff

- foundation.md planned "token columns / `connection_secrets`". Built as a separate
  `connection_credentials` table plus `oauth_attempts` and `oauth_selection_candidates`.
- P0 said fake provider responses would live in `apps/api/tests/support`. The simulator has to run as
  a Compose service for the browser, so it lives in `apps/api/devtools/meta_sim/`, outside the
  `flipos_instagram` package and refusing production. Test helpers stay in `tests/support`.
- The Prompt 1 draft page said "not scheduled (no Instagram account, …)". Now that an account can be
  connected, it says "not scheduled (scheduling, media and publishing are not built yet)". The
  Prompt 1 e2e check still matches ("not scheduled").
- The two synthetic `instagram_connections` seed rows from Prompt 1 are kept. They are now typed
  `environment='local-seed'`, `status='SYNTHETIC'` (a CHECK ties the two together), and the UI never
  treats them as a connection.

### What exists now

- **API**: a typed provider boundary (`providers/base.py`), a disabled default, a simulated Facebook
  Login adapter behind an egress allowlist (`providers/simulated.py`, `providers/registry.py`), the
  connection service (`services/connections.py`), AES-GCM token encryption with a versioned key ring
  (`services/crypto.py`), log redaction (`logredact.py`), client-scoped routes under
  `/api/clients/{id}/instagram`, the fixed callback `/api/instagram/callback`, a signed
  simulated-event endpoint, and CLI commands `connection-health`, `connection-renew`,
  `rotate-token-keys`, `purge-oauth-attempts`. `check-config` now prints the DB target (no password),
  the provider mode and the key-ring status.
- **Migration `0002`** (after `0001`, which is unchanged).
- **Simulator**: `meta-sim` Compose service under the `sim` profile, loopback port 8020.
- **Web**: `/settings/instagram` with the states Disabled / Not connected / Connected / Temporarily
  unavailable / Reconnect required, a "Simulated provider · not a real Instagram account" badge,
  the publishing-disabled badge, the account details (handle, type, Page, allowed actions,
  permissions, expiry or "unknown"), connect, chooser, check, reconnect and two-step disconnect.
  Header: nav links and a "Simulated Instagram provider" badge when the mode is simulated.

### Changed files

Created:

- `apps/api/migrations/versions/0002_instagram_connections_oauth.py`
- `apps/api/src/flipos_instagram/`: `logredact.py`, `providers/__init__.py`, `providers/base.py`,
  `providers/simulated.py`, `providers/registry.py`, `services/crypto.py`, `services/connections.py`,
  `api/instagram.py`
- `apps/api/devtools/meta_sim/__init__.py`, `apps/api/devtools/meta_sim/app.py`
- `apps/api/tests/`: `support/netguard.py`, `support/simflow.py`, `integration/test_connections.py`,
  `unit/test_connection_units.py`
- `apps/web/`: `lib/instagram.ts`, `lib/instagram.test.ts`, `components/InstagramPanel.tsx`,
  `app/settings/instagram/page.tsx`, `e2e/connect-ui.e2e.mjs`
- `scripts/e2e-connect.sh`, `docs/instagram/connections.md`

Modified:

- `apps/api/`: `pyproject.toml` (runtime `cryptography>=44`, `httpx>=0.28` moved from dev to runtime;
  pytest path adds `devtools`), `uv.lock` (44 packages; adds cryptography 51.0.1)
- `apps/api/src/flipos_instagram/`: `settings.py`, `models.py`, `schemas.py`, `errors.py`,
  `domain/permissions.py`, `api/auth.py` (logout and client switch invalidate open attempts),
  `main.py`, `cli.py`
- `apps/api/tests/`: `conftest.py`, `integration/test_migrations_and_seed.py`
- `apps/web/`: `lib/api.ts` (session type), `components/AppShell.tsx`, `app/drafts/[id]/page.tsx`
  (one line of copy), `next.config.ts` (callback path excluded from the request log)
- Root: `compose.yaml` (provider env, `meta-sim` service), `.env.example` (placeholders),
  `scripts/bootstrap-env.sh`, `scripts/check-ports.sh`, `README.md`
- `docs/instagram/`: `progress.md` (this record), `decisions.md` (appended), `foundation.md`
  (role matrix and deferred-table row)

Local, git-ignored: `.env` gained six keys from bootstrap (`INSTAGRAM_PROVIDER_MODE=disabled`,
`SIM_PORT`, `SIM_CLIENT_ID`, `SIM_CLIENT_SECRET`, `TOKEN_ENCRYPTION_KEYS`,
`TOKEN_ENCRYPTION_ACTIVE_KEY`). The 11 existing values were compared byte for byte against a backup
and are unchanged. See failure 3 below for one CR fix on a line bootstrap had just added.

Docker resources: rebuilt images `flipos-instagram-{api,migrate}` (new dependency); new container
`meta-sim` (same api image). Nothing removed or pruned. The named volume was kept.

### Commands actually run and results

| # | Command | Actual result |
|---|---|---|
| 1 | Baseline before any change: `docker compose run --rm --no-deps -T api pytest -p no:cacheprovider`; `… api ruff check src tests migrations`; `docker compose run --rm --no-deps -T web sh -c "npm run typecheck && npm test && npx next build"` | **61 passed** (1 Starlette deprecation warning); ruff clean; typecheck clean, **3 passed**, build OK |
| 2 | Baseline dev DB snapshot (`psql` in the db container) | alembic `0001`; 5 drafts all `DRAFT`; 9 revisions; 2 memberships; no leftover `flipos_test_*` databases. Draft id/client/revision/caption list saved outside the repo |
| 3 | `alembic revision --autogenerate` against a scratch DB `flipos_autogen2` (created, then dropped) | Draft of `0002`, then hand-written CHECKs, trigger and downgrade |
| 4 | `docker compose run --rm --no-deps -T api uv lock`, then `docker compose build api migrate` | Resolved 44 packages, added cryptography 51.0.1; images rebuilt |
| 5 | `scripts/bootstrap-env.sh` (after copying `.env` to a backup outside the repo) | `kept` ×11, `added` ×6; existing values identical to the backup |
| 6 | `scripts/check-ports.sh` | 3000, 8010, 5442 `ours`; 8020 `free` |
| 7 | `docker compose exec -T db pg_dump …` to a scratch file, then `docker compose run --rm --no-deps -T migrate flipos check-config` | 43 KB dump. Target confirmed `host=db port=5432 db=flipos user=flipos` before migrating |
| 8 | `docker compose up -d` | migrate ran `0001 → 0002` and exited 0; api healthy; `/health/ready` 200; drafts compared to the baseline: **identical** (id, client, revision, caption) |
| 9 | API tests (final): `docker compose run --rm --no-deps -T api pytest -p no:cacheprovider` | **109 passed**, 1 warning (same Starlette deprecation), 80 s. Runs use isolated `flipos_test_*` databases; a network guard blocks non-local DNS |
| 10 | `docker compose run --rm --no-deps -T api ruff check src tests migrations devtools` | **All checks passed** (6 findings fixed on the way: 4 autofix, SIM108, SIM105) |
| 11 | Web (final): `npm run typecheck`, `npx vitest run`, `npx next build` in the web image | typecheck clean; **7 passed** (3 old + 4 new); build OK, `/settings/instagram` static |
| 12 | `INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d` | api recreated in simulated mode; meta-sim up; `.env` still says `disabled` |
| 13 | `scripts/e2e-connect.sh` run 1 | **FAIL at step "choose client Acme and open Instagram settings"**, page path `/settings/instagram`, visible text "404 This page could not be found." The running Next dev server had not noticed the new route directory over the Windows bind mount. `docker compose restart web` fixed it |
| 14 | `scripts/e2e-connect.sh` runs 2 and 3 (run 3 after the key-line fix, see failure 3) | **PASS T2-13: 12 steps** both times: sign in → Acme → consent (avery) → chooser 4 rows, 1 ineligible with a reason → `@acme_roastery_sim` from results page two → Connected (simulated) → reload → Birch shows nothing and no Connect for the editor → back to Acme → confirmed disconnect → pre-existing draft `33b856bc…` "DRAFT · revision 1 · not scheduled" |
| 15 | Log scan: `docker compose --profile sim logs api web meta-sim` (2,637 lines) | unredacted `code=`/`state=`: **0**; fixture secret `SIMSECRET`: **0**; bearer values: **0**. Both callback hits are logged as `code=[redacted]&state=[redacted]` |
| 16 | Dev DB after the browser runs | drafts **identical** to the baseline; 5 `DRAFT`, 0 scheduled, 0 with a target; simulated row `DISCONNECTED`, 0 credentials, 0 open attempts, 0 attempts holding secrets; audit events `connect_started`, `candidates_found`, `connected`, `disconnected` with no secret-looking values |
| 17 | `docker compose --profile sim stop meta-sim`; `docker compose up -d` | api back to `disabled`, ready 200 |
| 18 | In WSL Ubuntu: `bash -n` on every `scripts/*.sh` | all 5 OK |
| 19 | Byte scan for CR in all 101 project text files | only `.env` (failure 3); fixed |

### Acceptance-case ledger (Prompt 2)

API test paths are under `apps/api/tests/`. "Pass" means the test ran and passed against real
PostgreSQL with the in-process simulator. It says nothing about Meta.

| Case | Status | Evidence |
|---|---|---|
| T2-01 · P0 wrong session, expired state, replay, changed client; one concurrent callback wins | **Pass** | `integration/test_connections.py::test_callback_rejects_wrong_session_expired_replay_and_changed_client`, `::test_only_one_of_two_simultaneous_callbacks_succeeds` |
| T2-02 · P0 cancel or partial scopes | **Pass** | `::test_cancel_and_partial_permissions_store_nothing` (missing scopes listed; no connection) |
| T2-03 · P0 correct Page on results page two; forged candidate | **Pass** (API and browser) | `::test_forged_or_foreign_selection_handle_is_rejected`, `::test_connect_select_page_two_reload_isolation_disconnect_and_drafts_survive`; command 14 |
| T2-04 · P0 personal, unlinked Page, Creator asking for Stories | **Pass** | `::test_ineligible_accounts_get_specific_messages_and_are_blocked` |
| T2-05 · P0 outage vs confirmed revocation | **Pass** (tests only; not exercised on the running stack) | `::test_health_check_retries_outage_and_blocks_only_on_confirmed_revocation` |
| T2-06 · P0 disconnect racing renewal; reconnect changing account | **Pass** | `::test_disconnect_racing_renewal_cannot_restore_credentials`, `::test_reconnect_with_a_different_account_requires_confirmation_and_never_moves_posts` |
| T2-07 · P0 fixture secret in a provider exception | **Pass** (tests, plus a live log scan) | `::test_provider_secrets_never_reach_logs_db_responses_or_redirects`, `::test_access_log_lines_are_redacted`, `unit/test_connection_units.py::test_redaction_keeps_uvicorn_access_log_working`, `::test_redaction_of_plain_and_split_messages`; command 15. No queue exists yet, so "queue messages" is vacuous until P5 |
| T2-08 · P1 key rotation; unknown expiry | **Pass** | `::test_key_rotation_keeps_old_records_readable_and_missing_key_fails_closed`, `unit/…::test_encrypt_decrypt_rotation_and_aad_binding`, `::test_bad_key_configuration_is_unavailable_not_a_crash`, `::test_unknown_expiry_is_not_invented` |
| T2-09 · P0 seeded 0001 → head, repeat, clean install | **Pass** (test and on the dev DB) | `integration/test_migrations_and_seed.py::test_seeded_0001_database_upgrades_to_0002_without_losing_data` (compares drafts, clients, captions, revisions, memberships; upgrades twice; downgrades to 0001 and upgrades again), `::test_blank_database_upgrade_matches_models_and_second_upgrade_preserves_rows`; commands 7–8 |
| T2-10 · P0 disabled mode; no real traffic; production refuses simulation; live publishing still blocks | **Pass** | `::test_disabled_mode_keeps_sign_in_and_drafts_working_and_blocks_connection`, `::test_unsafe_provider_configurations_refuse_to_start`, `::test_no_real_provider_traffic_happened_and_the_guard_works`, `::test_simulator_refuses_production`, `unit/…::test_egress_allowlist_blocks_other_hosts_before_any_socket` |
| T2-11 · P0 lost membership, logout, client change, another client's handle | **Pass** (API and browser for client switch) | `::test_lost_membership_logout_or_client_switch_never_creates_or_discloses_a_connection`, `::test_connection_endpoints_respect_roles_and_other_clients_get_404`; command 14 (Birch step) |
| T2-12 · P0 disconnect while a callback is paused; failed replacement | **Pass** | `::test_disconnect_during_paused_confirmation_wins_and_prior_generation_cannot_restore`, `::test_disconnect_during_paused_callback_discards_its_candidates`, `::test_failed_replacement_keeps_the_original_valid_connection` |
| T2-13 · P0 real-browser flow | **Pass** (2 of 3 runs; the failing run is recorded with its step in command 13) | `apps/web/e2e/connect-ui.e2e.mjs` via `scripts/e2e-connect.sh`; also `::test_connect_select_page_two_reload_isolation_disconnect_and_drafts_survive` |
| T2-14 · P1 looping cursor, malformed, timeout | **Pass** | `::test_loop_malformed_and_timeout_end_quickly_and_a_fresh_attempt_works`, `unit/…::test_adapter_timeout_and_tokens_never_in_urls` |

Also covered: signed deauthorize and data-deletion events (`::test_signed_deauthorize_and_data_deletion_events`),
identity immutability and namespaces (`::test_identity_columns_are_immutable_and_namespaces_are_enforced`).

Prompt 1 cases updated by this phase:

| Case | Update |
|---|---|
| T1-01 | **Still open.** Not re-run from a fresh checkout with a cold Docker cache, and the README was not typed literally in Ubuntu. The Docker cache was not cleared |
| T1-05 | **Connection endpoints now covered**: another client's connection, attempt or handle returns 404 and discloses nothing (`::test_connection_endpoints_respect_roles_and_other_clients_get_404`, `::test_lost_membership_…`). Media previews stay P3, bulk import P4 |
| T1-08 | **Still open** until the draft endpoint accepts assets (P3) |
| T1-11 | **0002 covered** by T2-09 above; the head hook now expects `0002` |

### Failures, skipped checks and known limits

1. **Access-log formatting broke, found by the live stack.** The first redaction filter replaced
   `record.args`; uvicorn's access formatter unpacks those args, so every access line raised
   "Logging error" and was dropped. Nothing leaked, but access logging was lost. The pytest suite missed it
   because TestClient never goes through uvicorn's formatter. Fixed by redacting each argument in place.
   A unit test now runs uvicorn's real `AccessFormatter`.
2. **Next dev did not pick up the new route** until `docker compose restart web` (Windows bind mount
   without file events). README troubleshooting now says so.
3. **Bootstrap wrote a CR into `.env`.** On this host `openssl rand -base64` ends lines with CRLF, and
   `tr -d '=\n'` left the `\r` on the new `TOKEN_ENCRYPTION_KEYS` line. Fixed in
   `scripts/bootstrap-env.sh` (both generators strip `\r`), and the trailing CR was removed from that
   one line only. No credential was encrypted with the old form (0 credentials at the time); a fresh
   bootstrap run in a scratch folder produces no CR.
4. Not run on the live stack: the outage, revocation, slow and malformed personas (covered by tests
   with the same simulator in process). No scheduled health checks or renewals exist yet, by design.
5. Not run: a fresh-checkout, cold-cache walkthrough (T1-01).
6. The Starlette TestClient `httpx` deprecation warning remains.
7. Rate limits remain per process and in memory (P5 moves them to Redis).
8. **No live callback or token verification was done or attempted.** Simulated results are kept
   separate from live readiness on purpose.

### Demo commands

```bash
INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d   # opt in for this run
# open http://localhost:3000 → sign in → Acme → Instagram → Connect simulated account → Avery → Allow
# → choose @acme_roastery_sim → reload → switch to Birch and back → Disconnect… → Drafts
scripts/e2e-connect.sh                                                 # same flow, automated
docker compose --profile sim stop meta-sim && docker compose up -d     # opt out (back to disabled)
```

### Next prerequisite

Prompt 3 (media) can start locally. Live connection work needs only these nonsecret facts from the
app owner: the login product, the approved permissions, the Graph API version, whether the test
account is eligible, and the registered callback URL.

---

## Prompt 1 record (2026-12-19)

(Kept as written at the end of Prompt 1. Updates to T1-01, T1-05, T1-08 and T1-11 are in the Prompt 2
record above.)

Environment: Windows 11 host, Docker Desktop 29.7.2 (WSL2 engine), Compose v5.5.1, WSL Ubuntu
running. Commands were run from Git Bash/PowerShell on the host. The documented scripts were also run
inside WSL Ubuntu. All Python and Node work ran in Linux containers.

### What exists now

- `apps/api`: FastAPI service and the single Python package `flipos_instagram` (API now, worker
  later). It provides session auth, CSRF, explicit CORS, rate limits, the membership-scoped role
  matrix, draft create/list/read/update, server-enforced transitions, idempotency receipts, typed
  errors, health probes, the `flipos` CLI (`wait-for-db`, `migrate`, `seed-dev`, `check-config`),
  and Alembic migration `0001`.
- `apps/web`: Next.js App Router pages for sign-in, the draft list and create form, and the draft
  editor with conflict and reload handling. The header shows the signed-in client, role, client
  switcher and a "Local-only mode · publishing disabled" badge.
- Root: `compose.yaml` (db → one-shot migrate → api → web, named volume `flipos_pgdata`, ports on
  127.0.0.1), bootstrap/port/smoke/e2e scripts, `.env.example` (placeholders only), README.
- Design reference: [foundation.md](foundation.md). Decisions and deviations from P0:
  [decisions.md § Prompt 1 decisions](decisions.md#prompt-1-decisions-2026-12-19).

### Changed files

Created:

- Root: `compose.yaml`, `.env.example`, `.gitignore`, `.dockerignore`, `.gitattributes`, `README.md`,
  `scripts/bootstrap-env.sh`, `scripts/check-ports.sh`, `scripts/smoke-draft-restart.sh`,
  `scripts/e2e-ui.sh`
- `apps/api/`: `pyproject.toml`, `uv.lock`, `.python-version`, `alembic.ini`, `Dockerfile.dev`,
  `.dockerignore`, `migrations/env.py`, `migrations/script.py.mako`,
  `migrations/versions/0001_initial_foundation.py`
- `apps/api/src/flipos_instagram/`: `__init__.py`, `settings.py`, `db.py`, `models.py`, `errors.py`,
  `security.py`, `auth.py`, `schemas.py`, `cli.py`, `main.py`, `domain/states.py`,
  `domain/permissions.py`, `services/drafts.py`, `services/idempotency.py`, `api/health.py`,
  `api/auth.py`, `api/drafts.py`, `api/clients.py` (plus empty `__init__.py` files)
- `apps/api/tests/`: `conftest.py`, `support/pgtest.py`, `support/factories.py`,
  `unit/test_state_machine_and_permissions.py`, `integration/test_auth.py`,
  `integration/test_drafts.py`, `integration/test_tenancy_and_roles.py`,
  `integration/test_db_constraints.py`, `integration/test_health.py`,
  `integration/test_migrations_and_seed.py`
- `apps/web/`: `package.json`, `package-lock.json`, `tsconfig.json`, `next.config.ts`,
  `postcss.config.mjs`, `vitest.config.mts`, `Dockerfile.dev`, `.dockerignore`, `app/layout.tsx`,
  `app/page.tsx`, `app/globals.css`, `app/login/page.tsx`, `app/drafts/page.tsx`,
  `app/drafts/[id]/page.tsx`, `components/AppShell.tsx`, `lib/api.ts`, `lib/api.test.ts`,
  `e2e/draft-ui.e2e.mjs`
- `docs/instagram/foundation.md`

Modified:

- `docs/instagram/decisions.md`: appended "Prompt 1 decisions". Earlier text was not changed.
- `docs/instagram/progress.md`: this file. The Prompt 0 record is kept verbatim below.
- Both P0 documents were converted from CRLF to LF line endings during a repo-wide normalization.
  The text is identical.

Generated, not hand-written: `apps/web/AGENTS.md` (written by `next dev` 16.5),
`apps/web/next-env.d.ts` and `apps/web/tsconfig.tsbuildinfo` (git-ignored), `apps/web/node_modules`
(Linux build, git-ignored), `apps/api/.ruff_cache` (git-ignored). `.vscode/settings.json` appeared
at the repo root during the session, probably from the editor. It was not created by this phase; only
its line endings were normalized.

Local, git-ignored: `.env`, created by `scripts/bootstrap-env.sh` with random secrets. On this
machine `API_PORT=8010` and `POSTGRES_PORT=5442`, because other projects' containers already hold
8000, 5432 and 5433.

Docker resources: images `flipos-instagram-{api,migrate,web}`; volume
`flipos-instagram_flipos_pgdata`; pulled `postgres:17-alpine`, `python:3.12-slim`,
`ghcr.io/astral-sh/uv:0.12`, `node:24-slim`, `mcr.microsoft.com/playwright:v1.66.1-noble` (about
2 GB, used only by the optional e2e script). The dev database holds one synthetic user, two synthetic
clients, two synthetic IG identity rows, and 5 synthetic drafts created by smoke and e2e runs.

### Commands actually run and results

| # | Command | Actual result |
|---|---|---|
| 1 | `docker version`, `docker compose version`, `node -v`, `uv --version`, `python --version` | First probe: daemon pipe not found (Docker Desktop was still starting). Rechecked: server 29.7.2, Compose v5.5.1, Node 26.7 on the host, uv 0.12.18, host Python 3.14.7 |
| 2 | `uv lock` / `uv sync` on the host | Lock resolved (43 packages). The downloaded CPython 3.12 venv was **blocked by Windows Application Control** (os error 4551). The venv was deleted; all Python then ran in containers |
| 3 | `scripts/bootstrap-env.sh` twice | First run added 11 keys; second printed `kept` for every key |
| 4 | `scripts/check-ports.sh` | `BUSY API_PORT=8000` and `BUSY POSTGRES_PORT=5432` (other projects: `fliphq-backend`, `urbansense-postgres`). Nothing stopped. Set 8010/5442 in `.env`; re-run showed all `free` |
| 5 | `alembic revision --autogenerate` (scratch DB `flipos_autogen`, later dropped) | Generated `0001`, then hand-added immutability triggers and rollback notes |
| 6 | `docker compose run --rm --no-deps api pytest` (first run) | **Hung**: a test left a session open, and its lock blocked the next test's `TRUNCATE`. Fixed the test, stopped my container. Two orphaned `flipos_test_*` databases from killed runs were dropped |
| 7 | `docker compose run --rm --no-deps api pytest` (final) | **61 passed**, exit 0. One warning: Starlette's deprecation of `httpx` in TestClient |
| 8 | `docker compose run --rm --no-deps api ruff check src tests migrations` | First run had 63 findings: 37 were EXE002 (Windows mount artifact), the rest import order, unused suppression and style. Rules pinned and issues fixed: **All checks passed** |
| 9 | Web, inside `node:24-slim`: `npm install`, `npm run typecheck`, `npm test`, `npx next build` | Lockfile created in Linux; typecheck clean; **3 passed**; production build OK with no warnings or deprecations |
| 10 | `docker compose up -d --build` | db healthy → `migrate` printed `database: reachable`, `migrations: at head`, exited 0 → api healthy → web up |
| 11 | `curl /health/live`, `curl /health/ready` | `{"status":"ok"}`; `{"status":"ready",...,"migrations":{"ok":true,"current":"0001","expected":"0001"}}` |
| 12 | `docker compose exec api flipos seed-dev` (×2, plus once after `down`/`up`) | First: created user 1, clients 2, memberships 2, connections 2. Later runs created 0 of everything |
| 13 | `scripts/smoke-draft-restart.sh create`, then `docker compose restart`, then `check <id>` | Same draft ID, caption, client and status DRAFT; `scheduled_at` null |
| 14 | `docker compose down` (no `-v`), `up -d`, then `check <id>` | Volume kept; migrate no-op at head; draft identical; DB: `acme-coffee-demo / DRAFT / unscheduled`; seed created 0 |
| 15 | `docker compose stop db`, then `curl /health/ready` and `/health/live`, then `start db` | 503 `{"database":{"ok":false,"error":"OperationalError",...}}` with no URL or password; live 200; ready 200 after start; draft intact |
| 16 | `API_PORT=8000 docker compose up -d --no-deps api`, then restored | `Bind for 0.0.0.0:8000 failed: port is already allocated`. Restored on 8010, healthy. The other project's container was untouched |
| 17 | `scripts/e2e-ui.sh create` (Playwright 1.66.1, ×4) | Run 1: my assertion read the textarea before React re-rendered (test bug, fixed). Run 2: TimeoutError; the step was not captured, suspected cold dev-route compile. Runs 3 and 4 passed: signed-in header shows "Acme Coffee (synthetic) (America/New_York) \| Local-only mode · publishing disabled", draft saved via UI, stale tab shows conflict, and "Reload latest" shows the winning revision |
| 18 | `docker compose down`, `up -d`, then `scripts/e2e-ui.sh check <id>` | Fresh browser signed in again and reopened the draft: caption intact, "DRAFT · revision 2 · not scheduled". DB: 5 drafts, 0 with a schedule time |
| 19 | Inside WSL Ubuntu: `bootstrap-env.sh`, `check-ports.sh`, `docker compose ps`, `curl /health/ready` | Bootstrap kept every key; compose and readiness OK. `check-ports.sh` first reported this stack's own ports as busy (fixed to say `ours`), then failed with `bash\r` because host-side edits had written CRLF. All files were normalized to LF and `.gitattributes` added; re-run in WSL gave exit 0 |

### Acceptance-case ledger (Prompt 1)

| Case ID | Scenario | Expected outcome | Status | Test path / evidence |
|---|---|---|---|---|
| T1-01 · P0 | Clean folder with only Prompt 0 notes, no external credentials | Documented setup starts web, API and DB; readiness succeeds; no live provider call | **Pass, with a caveat**: done in this folder (which started with only the two notes) by following the README steps. Not re-run from a fresh checkout with an empty Docker cache. No provider code exists, and `LIVE_PUBLISHING_ENABLED=true` is refused at startup | Commands 3, 10–12; README "First-time setup"; `settings.py` guard |
| T1-02 · P0 | Text-only draft, restart without removing volumes, sign in again | Same draft ID and caption under the correct client; nothing scheduled | **Pass** (API and UI) | Commands 13, 14, 17, 18; `tests/integration/test_drafts.py::test_draft_survives_new_process_state_and_new_login`; `apps/web/e2e/draft-ui.e2e.mjs` |
| T1-03 · P0 | Repeat initialization, migration and seeding | No duplicate clients or memberships; drafts and local secrets intact | **Pass** | Commands 3, 12, 14; `tests/integration/test_migrations_and_seed.py::test_seed_is_idempotent_and_preserves_drafts_and_password` |
| T1-04 · P1 | DB temporarily unavailable, or a default port occupied | Readiness or startup reports the real problem; README explains recovery without erasing data | **Pass** | Commands 4, 15, 16; `tests/integration/test_health.py::test_ready_reports_real_problem_when_db_unreachable`; README "Port conflicts" and "Troubleshooting" |
| T1-05 · P0 | User substitutes another client's post, media, audit or import ID | No data or mutation crosses the membership boundary | **Pass for posts, asset metadata, audit events and memberships.** Import IDs: no import endpoint exists yet (P3/P4); the same `ClientDep` guard and a test must ship with it. Media byte previews likewise arrive in P3 | `tests/integration/test_tenancy_and_roles.py::test_cannot_touch_another_clients_post_media_audit_or_import_ids`, `::test_unauthenticated_requests_are_rejected_everywhere`, `::test_changed_membership_takes_effect_on_next_request` |
| T1-06 · P0 | Editor grants themselves admin or approves without permission | Server denies regardless of hidden UI | **Pass** | `test_tenancy_and_roles.py::test_editor_cannot_grant_themselves_admin`, `::test_approval_requires_permission_regardless_of_ui`, `::test_viewer_is_read_only`, `::test_admin_can_change_roles_but_not_remove_last_admin` |
| T1-07 · P0 | Two concurrent identical create requests | One post and one receipt; replays return the same resource | **Pass** (6 concurrent threads, barrier-synchronized, real PostgreSQL) | `tests/integration/test_drafts.py::test_concurrent_identical_creates_share_one_effect`, `::test_replay_returns_same_resource` |
| T1-08 · P0 | Same key with an edited caption or a different asset ID | 409; original preserved | **Pass for the edited caption.** Different asset ID: not testable yet, because drafts cannot reference assets until P3. The hash covers the whole canonical body, so an asset field will be covered automatically; add the test in P3 | `tests/integration/test_drafts.py::test_same_key_different_payload_is_409_and_original_preserved` |
| T1-09 · P0 | Two tabs edit revision 4 simultaneously | One wins; the stale tab gets a conflict and can reload | **Pass** (API and UI) | `tests/integration/test_drafts.py::test_two_tabs_editing_revision_4`; command 17 (UI conflict and reload) |
| T1-10 · P0 | Foreign asset or duplicate carousel position inserted directly | Database constraints reject it | **Pass** | `tests/integration/test_db_constraints.py::test_foreign_asset_rejected_by_database`, `::test_duplicate_carousel_position_rejected_and_order_is_valid`, `::test_media_cannot_claim_another_tenants_revision` (+ immutability, audit append-only, target and time checks) |
| T1-11 · P1 | Initial migration on a blank DB, then an upgrade check on seeded data | A second upgrade to head preserves rows; later migrations tested against the seeded prior revision | **Pass for revision 0001.** Prior-revision testing is enforced as a rule: `test_previous_revision_upgrade_hook_is_ready` fails when a new head appears without its seeded-upgrade test | `tests/integration/test_migrations_and_seed.py::test_blank_database_upgrade_matches_models_and_second_upgrade_preserves_rows`, `::test_downgrade_then_upgrade_round_trip_on_scratch_database`; command 14 (migrate re-run at head on seeded dev data) |

### Failures, skipped checks and known limits

- Not run: a fresh-checkout run with an empty Docker build cache (T1-01 caveat); README steps typed
  literally in an Ubuntu shell from start to finish (the scripts, Compose and health checks were run
  in WSL; image builds and tests were run from the Windows host against the same Docker engine).
- One Playwright run timed out at an uncaptured step and was not investigated further, because the two
  following runs passed. Treat the e2e script as a manual check, not a CI gate, until it has a retry or
  trace.
- Rate limits are per API process and in memory; they move to Redis in P5.
- `allowed_actions` in responses is a UI hint only. The server re-checks role, state, version,
  schedulability and client policy on every transition.
- Approval and scheduling cannot succeed through the API yet. That is intentional: schedulability
  validation requires an IG identity, media and a time, which arrive in P2–P4. Approval permission
  checks are tested on posts inserted directly.
- Deferred tables (`publish_attempts`, `outbox_events`, `provider_events`, `import_records`, token
  storage) and their uniqueness rules are specified in foundation.md and are not created yet.
- Starlette warns that TestClient's use of `httpx` is deprecated. This is harmless now; revisit when
  bumping Starlette.
- No calendar (Prompt 7), no media upload (P3), no OAuth (P2), no worker or Redis (P5).

### Next prerequisite

Prompt 2 (OAuth) can start locally with no credentials: synthetic OAuth flow, encrypted token
storage, connection records reusing `instagram_connections`, and the adapter disabled by default. A
**real** callback still needs the owner's decisions listed in decisions.md (login product, pinned
Graph version and host, scopes, redirect URIs, review status, test account). Also add, as each phase
lands: the T1-05 import/media checks (P3), the T1-08 different-asset check (P3), and a
seeded prior-revision upgrade test for every new migration.

---

## Prompt 0 record (text kept verbatim; headings demoted one level)

### Current phase (at the time)

Prompt 0 — plan from an empty folder. Planning is complete. Stop here; do not install packages, initialize an application, create containers, connect accounts, or publish anything.

### Actual checks run

Date checked: 2026-12-19. Working directory: `D:\FlipOS`.

| Check | Command actually run | Actual result |
|---|---|---|
| Empty-folder inspection | `Get-ChildItem -Force | Select-Object Mode,Length,LastWriteTime,Name` and `rg --files -g '!*\\.git*'` | No output: no visible files, no project files, and no Git metadata were present. |
| Local date | `Get-Date -Format yyyy-MM-dd` | `2026-12-19`. |
| Tool availability | `Get-Command docker,node,python,python3,wsl,git -ErrorAction SilentlyContinue | Select-Object Name,Source,Version` | Found Docker Desktop executable, Node `26.7.0.0`, Python/Python3 Windows launcher entries, WSL `10.0.26100.9818`, and Git `2.55.0.5`. The Python launcher did not report an interpreter version. |
| Official documentation review | Web search/open of Meta developer documentation | Reviewed official Meta pages for Instagram API changelog, Graph API getting started, Facebook Login overview, IG User/media/media_publish references, rate limits, error handling, Insights/App Review. Exact selected product/version configuration was not available and was not inspected. |
| Acceptance review | Manual review against the plan | T0-01 through T0-04 are marked “Pass — reviewed against plan” in `decisions.md`; no runtime checks were claimed. |

### Changed files

Created only:

- `docs/instagram/decisions.md` — architecture, phase plan, provider evidence, isolated assumptions, capabilities contract, open decisions, tree, Prompt 1 bootstrap, and P0 acceptance review.
- `docs/instagram/progress.md` — this ledger.

No other files were created or changed. No packages were installed. No command that initializes an application or starts Docker was run.

### Failures, skipped checks, and missing evidence

- No command failures occurred in the checks above.
- Skipped by design: Python runtime version, WSL distro readiness, Docker daemon/Compose startup, dependency installation, database migration, web/API startup, tests, OAuth, R2, Meta app inspection, live provider calls, and publishing. These belong to later phases and are not P0 evidence.
- Meta credentials, Meta app access, SSO/company integration, cloud services, R2 credentials, and provider test account are unavailable/unconfirmed. This does not block local development because the plan uses synthetic auth and provider fixtures.
- The official references reviewed do not authorize a single current pinned Graph version or all requested media limits/lifetimes/polling/story rules for this project. The capabilities contract consequently has null version/host, empty limits, and all live features disabled.
- No company answers exist yet for access/approval, timezone authority, delay, late-post behavior, retention, or upload budget.

### Acceptance-case ledger

| Case ID | Scenario | Expected outcome | Status | Test path |
|---|---|---|---|---|
| T0-01 | No credentials or no confirmed login product | Offline development remains possible; blockers are listed; live publishing stays disabled. | Pass — plan review only | `docs/instagram/decisions.md`: guardrails, provider record, isolated Facebook Login assumption |
| T0-02 | Empty directory with no `.git`, code or package files | Create the two planning documents without requesting a repository or generating the application. | Pass — plan review only | Actual empty-folder check above; only `docs/instagram/decisions.md` and `docs/instagram/progress.md` created |
| T0-03 | Two sources disagree on a media limit | Document both and require pinned-version evidence or keep disputed range disabled. | Pass — plan review only | `decisions.md`: capabilities contract and missing-evidence section |
| T0-04 | Task resumed in a new coding tool | Handoff explains how to begin Prompt 1 and preserves confirmed decisions. | Pass — plan review only | `decisions.md`: Prompt 1 bootstrap; this handoff |

### Handoff to Prompt 1 (at the time)

Ready locally: begin the runnable foundation using the proposed Next.js/FastAPI/PostgreSQL/Redis/Celery/Alembic/Compose tree, with synthetic local login and a seeded synthetic client. The first demonstration is a text-only draft that survives service/browser restart. Keep the provider adapter disabled and test doubles under `apps/api/tests/support`.

Before any live operation, the app owner must decide the login product (the current brief’s Facebook Login assumption versus Instagram Login), pinned Graph version/host, scopes and access level, eligible account types and Page linkage, token lifecycle, redirect URIs, review/verification, test account, tenant/role mapping, timezone/approval/late-post policy, retention, and upload budget. Do not infer these from the local demo.

Next prerequisite: Prompt 1 may proceed without credentials. Its first external prerequisite is only a working Docker Desktop + WSL2/Linux environment; if unavailable, run the API/web locally with isolated PostgreSQL/Redis alternatives only after documenting that deviation. Live OAuth and publishing remain blocked until the owner supplies and authorizes the provider decisions above.
