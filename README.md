# FlipOS Instagram Scheduler (PublishFlow)

**Going live?** Start with [docs/instagram/deployment.md](docs/instagram/deployment.md) (server, Cloudflare R2, commands), then
[docs/instagram/live-meta.md](docs/instagram/live-meta.md) (Meta app, checklist). Music: [docs/instagram/audio.md](docs/instagram/audio.md).
What is still missing: `docker compose run --rm --no-deps api flipos config-check`. The rest of this page describes local development.

A standalone Instagram scheduler, built in phases. Today you can sign in locally, pick a client, save
and reopen drafts, upload and verify images and short videos, and attach them in order (single image,
carousel or reel). **Local-only mode:** no Meta/Instagram, Cloudflare R2 or other external credentials
are used or needed by default, and live publishing is disabled. You can also save a schedule for one post or
import a month of posts from CSV. An optional background dispatcher (off by default) prepares scheduled
posts locally and hands them off at the due time to `AWAITING_PUBLISHER`. Nothing publishes yet. Every
page shows "Simulation only · publishing disabled".

```
apps/web      Next.js 16 (App Router) + TypeScript + Tailwind 4   -> http://localhost:${WEB_PORT}
apps/api      FastAPI + Pydantic v2 + SQLAlchemy 2 + Alembic        -> http://localhost:${API_PORT}
media-worker  same image as api; verifies uploads in a sandbox (no internet, read-only, no host port)
db            PostgreSQL 17, persistent named volume flipos_pgdata (bound to 127.0.0.1 only)
media bytes   named volume flipos_media (shared by api and media-worker)
```

The browser only talks to the web origin; `/api/*` is proxied to the API so the session cookie
stays same-origin. Design notes: [docs/instagram/foundation.md](docs/instagram/foundation.md).
Planning and progress: [docs/instagram/decisions.md](docs/instagram/decisions.md),
[docs/instagram/progress.md](docs/instagram/progress.md).

## Prerequisites (WSL2 Ubuntu or Linux)

| Tool | Version used here | Notes |
|---|---|---|
| Docker Engine / Docker Desktop with WSL2 integration | Docker 29.7, Compose v5.5 | Compose v2.20+ is enough (`service_completed_successfully`) |
| bash, grep, sed, openssl (or `/dev/urandom`) | any | used by `scripts/*.sh` |
| curl | any | optional, for verification |

No local Python or Node install is required: everything runs in containers. On Windows, run the
commands from an Ubuntu (WSL2) shell in the project folder (for example `cd /mnt/d/FlipOS`).
Git Bash also works.

Image and runtime versions: Python 3.12 (`python:3.12-slim`), Node 24 LTS (`node:24-slim`),
PostgreSQL 17 (`postgres:17-alpine`). Exact library versions are pinned by
[apps/api/uv.lock](apps/api/uv.lock) and [apps/web/package-lock.json](apps/web/package-lock.json);
the main ones are listed in [docs/instagram/foundation.md](docs/instagram/foundation.md#versions).

## First-time setup

```bash
# 1. Create the git-ignored .env with random local secrets. Safe to repeat: it only ADDS missing keys
#    and never changes a value that is already there.
./scripts/bootstrap-env.sh

# 2. Check that the host ports are free. This only reports; it never stops anything.
./scripts/check-ports.sh

# 3. Build and start. Order: db (healthy) -> migrate (waits for db, runs migrations once, exits) -> api -> web
docker compose up -d --build

# 4. Create the synthetic local user and two synthetic clients. Idempotent: safe to repeat.
docker compose exec api flipos seed-dev
```

Sign in at `http://localhost:3000` (or your `WEB_PORT`) as `local.operator@example.test`. The password
is random and exists only in your `.env`. Read it yourself; no script prints it:

```bash
grep '^LOCAL_USER_PASSWORD=' .env
```

The seed creates **Acme Coffee (synthetic)**, where the local user is `admin`, and
**Birch Studio (synthetic)**, where the user is `editor` and approval is required. Each has one
synthetic Instagram identity row, which is not a real account and is not used yet. There is no
signup endpoint.

## Instagram connection (simulated, off by default)

**Instagram** in the header opens `/settings/instagram`. By default the provider is **Disabled**:
drafts work and nothing can connect. To try the full connect round trip against a local simulator
(no Meta account, no network traffic beyond your machine):

```bash
INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d   # opt in for this run
./scripts/e2e-connect.sh                                               # optional automated browser check
docker compose --profile sim stop meta-sim && docker compose up -d     # opt out (back to disabled)
```

Then sign in, choose Acme, open **Instagram**, **Connect simulated account**, pick **Avery** on the
synthetic consent page, choose **@acme_roastery_sim**, and later **Disconnect…**. Everything is
labelled "simulated", and publishing stays disabled. A simulated connection proves nothing about a
real Meta app. Details, personas, key rotation and the safety model:
[docs/instagram/connections.md](docs/instagram/connections.md).

## Media (upload, verify, attach)

Open a saved draft, choose a **Format** (Single image, Carousel, Reel), then drop or pick files. Each
file shows "Uploading n%", then "Checking the file…", then "Verified" (or an error that says what to
do). Reorder with ↑/↓ and **Save changes**. JPEG and MP4/MOV (H.264/AAC) are accepted. A `.png` is
converted to JPEG and marked "Converted from PNG". A PNG renamed to `.jpg` is refused with a remedy.
The bytes live in the `flipos_media` volume, so they survive `docker compose restart` and `down`/`up`.

```bash
docker compose logs -f media-worker                 # verification jobs
docker compose exec api flipos check-config         # shows "media storage ok" and the limits
docker compose exec api flipos media-cleanup        # dry run: what would be removed
docker compose exec api flipos media-cleanup --apply
./scripts/e2e-media.sh                              # optional: full demo in Playwright on an ISOLATED stack
```

`scripts/e2e-media.sh` uses its own Compose project (`flipos-e2e`) with its own volumes and no host
ports, and removes it afterwards (`--keep` to inspect). It never touches your drafts or media.
Storage defaults to `STORAGE_BACKEND=local`. R2 is optional, has not been verified live, and needs the
`R2_*` values in `.env`. Limits, error codes, the worker sandbox, cleanup scopes, backup and the
migration rollback are covered in [docs/instagram/media.md](docs/instagram/media.md).

## Scheduling and monthly import (records only, no dispatch)

Schedules can only be saved against an **explicitly connected simulated account**. In the default
disabled mode, drafts still work but **Schedule** explains that no destination is connected. To try it:

```bash
INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d   # opt in for this run
# sign in -> Acme -> Instagram -> Connect simulated account -> @acme_roastery_sim
docker compose --profile sim stop meta-sim && docker compose up -d     # opt out (back to disabled)
```

- **One post:** open a draft. In **Schedule**, choose date, time and time zone, tick the destination
  confirmation, then **Schedule** (or **Submit for approval** where approval is required). The same panel
  offers **Reschedule** and **Cancel**. **Schedule** in the header lists the month with filters.
- **A month:** **Import month** → download the template → choose the CSV and the media files. Files upload
  one by one through the normal media pipeline, with bounded concurrency. → **Preview** (nothing is created)
  → fix errors and **Preview again** → tick the confirmation → **Confirm import** once. Replaying the same
  import creates nothing new. If the response is lost, reopening the page recovers the receipt with the
  original key.

The CSV header is exactly `external_id,format,asset_names,caption,hashtags,local_date,local_time,timezone,utc_offset`.
Rules, error codes, idempotency and recovery: [docs/instagram/scheduling.md](docs/instagram/scheduling.md).

```bash
./scripts/e2e-schedule.sh   # optional: the 31-row month demo in Playwright on an ISOLATED stack (sim mode)
./scripts/e2e-flows.sh      # optional: drafts + simulated connect browser flows on an ISOLATED stack
```

Both scripts use the `flipos-e2e` Compose project with no host ports and remove it afterwards. They
never touch your drafts, connections or media. The older `e2e-ui.sh` and `e2e-connect.sh` run against
**your dev stack** and create data there; prefer the isolated scripts.

## Background dispatch (off by default; simulation only)

With `DISPATCH_ENABLED=true` and the `dispatch` Compose profile, four small services and a private
Redis run saved schedules in the background:
- they **prepare** posts locally before the due time;
- they **hand them off** at or after it, to `AWAITING_PUBLISHER` ("waiting for publisher (simulation,
  not published)").

Nothing is sent to Instagram. PostgreSQL is the source of truth and its clock is the only clock. A
lost Redis message, a killed worker or a Redis restart are recovered automatically. A post that cannot
be handed off within 10 minutes of its due time becomes `MISSED`.

```bash
bash scripts/bootstrap-env.sh                 # adds DISPATCH_ENABLED=false and REDIS_PASSWORD only if missing
# set DISPATCH_ENABLED=true (and INSTAGRAM_PROVIDER_MODE=simulated) in .env, then:
docker compose --profile dispatch up -d --wait
docker compose exec api flipos dispatch-status
docker compose exec api flipos dispatch-pause --global --reason "maintenance"   # and dispatch-resume
./scripts/e2e-dispatch.sh   # optional: real Redis + Celery demo with a worker kill and a Redis restart, ISOLATED project
```

`/schedule` shows planned and observed times, pauses and component heartbeats. Admins can pause a client
there. The runbook is [docs/instagram/dispatch.md](docs/instagram/dispatch.md).

## Simulated publishing (off by default; local simulator only)

With `PUBLISH_SIMULATION_ENABLED=true` (plus `INSTAGRAM_PROVIDER_MODE=simulated` and `DISPATCH_ENABLED=true`)
the dispatcher goes one step past `AWAITING_PUBLISHER`: it creates containers, polls them and sends ONE
final publish request to the **local simulator**, then reconciles an unknown outcome by reads only. Nothing
reaches Meta, Instagram or R2; live publishing stays refused at startup, and every state is labelled
"simulation". The simulator keeps its own durable request ledger, so a claim like "one publish request,
one committed effect" is checked against the simulator, not the app database. There is no exactly-once
guarantee and no force-publish; see [docs/instagram/publishing.md](docs/instagram/publishing.md).

```bash
scripts/e2e-publish.sh        # isolated project: IMAGE, REELS, STORIES, CAROUSEL; commit-then-drop,
                              # worker SIGKILL, Redis restart; checks the simulator's counts; tears down
```

## Verify

```bash
curl -s http://localhost:${API_PORT:-8000}/health/live    # {"status":"ok"}: process is up
curl -s http://localhost:${API_PORT:-8000}/health/ready   # 200 "ready": DB reachable AND migrated to head
docker compose ps                                          # api "healthy", migrate "exited (0)"
./scripts/smoke-draft-restart.sh create                    # creates a draft through the web origin
```

Tests (run inside the API container; they create and drop their own `flipos_test_*` database and never
touch your data):

```bash
docker compose run --rm --no-deps api timeout 900 pytest   # API unit + integration tests (~3 min; media uses a temp dir)
docker compose run --rm --no-deps api ruff check src tests migrations devtools
docker compose run --rm --no-deps web npm test          # web unit tests
docker compose run --rm --no-deps web npm run typecheck
./scripts/e2e-ui.sh create        # optional browser check (pulls the ~2 GB Playwright image once)
```

## Stop, start, restart (data is kept)

```bash
docker compose stop        # stop containers, keep them
docker compose start       # start again
docker compose restart     # restart everything
docker compose down        # remove containers and network; the flipos_pgdata volume is KEPT
docker compose up -d       # recreate; migrate re-runs and is a no-op at head
```

Your drafts live in the named volume `flipos_pgdata` and uploaded media in `flipos_media`. Only
`docker compose down -v` or `docker volume rm …` deletes them. Do not use either unless you mean to
erase local data.

## Port conflicts

Defaults are `WEB_PORT=3000`, `API_PORT=8000` and `POSTGRES_PORT=5432`, all bound to `127.0.0.1`.
If one is taken (another project, a local PostgreSQL), `./scripts/check-ports.sh` reports it and
`docker compose up` fails with `Bind for 0.0.0.0:8000 failed: port is already allocated`. Nothing is
killed. To fix:

```bash
sed -i 's/^API_PORT=.*/API_PORT=8010/' .env      # or edit .env by hand; same for WEB_PORT / POSTGRES_PORT
./scripts/check-ports.sh
docker compose up -d
```

Changing a host port does not touch data. The containers still talk to each other on their internal
ports.

## Troubleshooting

| Symptom | Cause | Recovery (no data loss) |
|---|---|---|
| `required variable POSTGRES_PASSWORD is missing` | `.env` not created | `./scripts/bootstrap-env.sh` |
| `/health/ready` returns 503 with `"database": {"ok": false, "error": "OperationalError"}` | DB stopped, restarting or unreachable | `docker compose ps db`; `docker compose start db`; readiness recovers by itself. Liveness stays 200. |
| `/health/ready` returns 503 with `"migrations": {"ok": false, ...}` | schema is behind the code (for example still at `0003` after updating to the scheduling code, which needs `0004`) | Back up first (see [media.md](docs/instagram/media.md)), then `docker compose run --rm migrate` (or `docker compose up -d`, which runs it) |
| A new page such as `/schedule` or `/imports` returns 404 in dev, but other pages work | the long-running Next dev server did not register a new route folder | `docker compose restart web` (volumes and data are kept) |
| `migrate` exits non-zero: `database: NOT reachable after 60s` | DB never became healthy | `docker compose logs db`; fix, then `docker compose up -d` |
| `seed-dev: LOCAL_USER_PASSWORD ... is not set` | old `.env` without that key | `./scripts/bootstrap-env.sh` (adds only the missing key), then seed again |
| `seed-dev refused: APP_ENV is not 'development'` | by design | seeding is development-only |
| sign-in returns 429 | login rate limit (10/min per IP and per email) | wait for the `Retry-After` seconds |
| `password authentication failed` after you edited `POSTGRES_PASSWORD` | PostgreSQL keeps the password from the volume's first start | change it back in `.env`; do not delete the volume |
| web shows "Cannot reach the API" | api not healthy yet | `docker compose ps`, `docker compose logs api` |
| api exits: `ModuleNotFoundError: cryptography` after updating | image built before Prompt 2 dependencies | `docker compose build api migrate && docker compose up -d` |
| `/settings/instagram` (or another new page) shows 404 in dev | the Next dev server missed new files on a Windows bind mount | `docker compose restart web` |
| Instagram panel: "token encryption key is not configured" | `TOKEN_ENCRYPTION_KEYS` / `TOKEN_ENCRYPTION_ACTIVE_KEY` missing or invalid | `./scripts/bootstrap-env.sh` (adds only missing keys), then `docker compose up -d`. Drafts keep working meanwhile |
| api refuses to start: simulated mode with `META_APP_ID`/`META_APP_SECRET` set, or in production | by design: simulator and live credentials never mix | unset the `META_*` values, or use `INSTAGRAM_PROVIDER_MODE=disabled` |
| Connect says "provider is temporarily unavailable" / "did not answer in time" | simulator stopped or slow | `docker compose --profile sim ps`; start it; try again. Nothing was changed |
| api exits: `ModuleNotFoundError: PIL` / `boto3`, or videos fail with "verification unavailable" | image built before Prompt 3 (no Pillow/ffmpeg) | `docker compose build api migrate media-worker && docker compose up -d` |
| Media panel: "Uploads are not configured on this server", or check-config shows `media storage: … status=` other than `ok` | `MEDIA_SIGNING_KEY` missing, or R2 selected without its settings | `./scripts/bootstrap-env.sh` (adds only missing keys); keep `STORAGE_BACKEND=local`; `docker compose up -d`. Drafts keep working |
| A file stays at "Checking the file…" | `media-worker` not running | `docker compose ps media-worker`; `docker compose up -d media-worker`. Jobs are picked up; nothing is lost |
| Large upload fails with 500 at the web origin | web started from an old `next.config.ts` (10 MB proxy cap) | `docker compose restart web` |
| "Media storage is full" (507, `storage_full`) | the media volume or disk is full | free space, then **Retry**; the draft is unchanged. `flipos media-cleanup` shows what can go |

Back up before risky work (database first, then media; details in
[media.md](docs/instagram/media.md#backup-and-restore-database-and-media-together)):
`mkdir -p backups && docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > backups/flipos-db.dump`.
`backups/` is git-ignored.

## Safety switches

- `LIVE_PUBLISHING_ENABLED` must be `false`. The API refuses to start if it is `true`, because no live
  provider adapter exists.
- `CORS_ORIGINS` is an explicit list. `*` is rejected.
- `APP_ENV=production` requires `COOKIE_SECURE=true`.
- No Meta, R2 or other external credentials are used. `INSTAGRAM_PROVIDER_MODE` is `disabled` by
  default, `simulated` only in development or test and never with `META_*` values set, and `live` is
  refused at startup.
- `DISPATCH_ENABLED` is `false` by default. Dispatch services without a valid broker URL, or with the
  flag off, stay idle and report why. The broker URL is never printed or logged.
- `PUBLISH_SIMULATION_ENABLED` is `false` by default and is refused in production. It only ever talks to
  the local simulator; the simulator's fault and ledger routes need `SIM_ADMIN_CONTROLS=true` (default
  `false`).
