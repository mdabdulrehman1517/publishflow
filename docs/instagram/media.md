# Media: upload, verify and attach (Prompt 3)

Operator and developer reference. Decisions are in [decisions.md § Prompt 3](decisions.md#prompt-3-decisions-2026-12-19),
the run record and acceptance ledger in [progress.md](progress.md).

**Scope.** Local storage is implemented and verified end to end. The Cloudflare R2 adapter is
implemented and tested against a stub transport with a fake clock only. **Live R2 and any real
Instagram fetch of media are unverified.** Nothing here publishes, schedules or creates provider
containers.

## How a file becomes a draft item

```
browser                         api                              media-worker (no internet)
  │ POST …/media/uploads ───────▶ check type/size/purpose, reserve quota
  │◀── upload_id + PUT capability (15 min)
  │ PUT bytes (streamed, bounded) ▶ staging/<client>/<upload>        (local)  | R2 directly (r2)
  │ POST …/uploads/{id}/complete ▶ copy staging → snapshots/…/<token>  (one snapshot wins)
  │                                 queue one verify job ─────────────▶ claim (lease), hash the
  │ GET …/uploads/{id} (poll) ◀──── RECEIVED / VERIFYING                snapshot, sniff real type,
  │                                                                     Pillow / ffprobe / full ffmpeg
  │                                 READY + asset  ◀─────────────────── decode, PNG → JPEG if declared PNG
  │ PATCH …/drafts/{id} {format, media:[asset ids…]} → new revision, ordered items, still DRAFT
```

Upload lifecycle (`media_uploads.status`, separate from the post state machine):
`ISSUED → RECEIVED → VERIFYING → READY`, or `REJECTED` (invalid media, permanent), `FAILED`
(temporary problems exhausted their retries), `EXPIRED`, `CANCELLED`. A finished transfer is
`RECEIVED`, never `READY`: the editor shows "Checking the file…" until the worker has verified it.

## Routes

All client routes use the session cookie and membership. Mutations also need `X-CSRF-Token`, an
allowed `Origin`, and pass the per-session rate limit. Another client's upload or asset is a plain
**404** (no existence oracle). Roles: `asset.read` (viewer and up) for status, capabilities and
previews; `asset.upload` (editor, admin) for everything else. Only the person who started an upload
can complete, cancel or retry it.

| Method and path | Purpose | Body / notes |
|---|---|---|
| `GET /api/clients/{cid}/media/capabilities` | Profiles and limits the UI checks against | No secrets, no paths. `uploads_enabled:false` when storage is misconfigured |
| `POST /api/clients/{cid}/media/uploads` → 201 | Presign: validate, reserve quota, issue PUT | `{filename, content_type, size, purpose}`; purpose `FEED_IMAGE`\|`CAROUSEL`\|`REEL`\|`STORY`. Filename is a display label only |
| `PUT /api/media/uploads/{uid}/content` | Local storage only. Streams to staging, stops at the declared size | Capability in **headers** `X-Upload-Expires`, `X-Upload-Signature` (never in the URL), plus the signed `Content-Type`. No cookie needed |
| `POST /api/clients/{cid}/media/uploads/{uid}/complete` | Snapshot the bytes, queue verification | Replays return the same result; concurrent calls converge on one snapshot |
| `GET /api/clients/{cid}/media/uploads/{uid}` | Status; `asset` only once `READY`; `error {code,message,remedy}` otherwise | Poll this |
| `POST …/uploads/{uid}/cancel` | Cancel an open upload; releases its quota once | A `READY` upload is not cancelled |
| `POST …/uploads/{uid}/retry` → 201 | New generation after expiry, an interrupted transfer or a temporary failure | Old attempt becomes `CANCELLED (replaced)` |
| `GET /api/clients/{cid}/assets/{aid}` | Verified metadata | Never the storage key |
| `GET /api/clients/{cid}/assets/{aid}/preview` | `READY` bytes; one `Range` per request, at most 8 MiB per response | `Cache-Control: private`, `nosniff`, `CSP: sandbox` |
| `POST/PATCH /api/clients/{cid}/drafts[/{id}]` | `format` and ordered `media` (asset ids) | Omitted `media` on PATCH keeps the current items; `[]` detaches all |
| `GET /api/media/delivery/{aid}?exp=&sig=` | Local only. Time-limited read used by the delivery contract | Not used by any scheduler yet |

The API never accepts a storage key, path or URL from a client.

### Stable error codes

| HTTP | `error.code` | When |
|---|---|---|
| 422 | `unsupported_type` | Declared type is not JPEG, PNG, MP4 or MOV |
| 422 | `media_rejected` (field `empty_file`) | Declared size 0 |
| 422 | `too_large` | Declared size above the per-kind limit (`details.max_bytes`) |
| 422 | `media_invalid` | Purpose/kind mismatch, or the composed draft does not fit the format (field-level issues with suggestions) |
| 422 | `asset_unavailable` | Draft names an unknown, foreign (same answer), duplicate (`duplicate_asset`) or unverified (`asset_not_ready`) asset |
| 409 | `quota_exceeded` | Client budget would be exceeded (`details.used_bytes/quota_bytes`) |
| 429 | `too_many_uploads`, `rate_limited` | Open-upload cap per client; uploads per minute per session |
| 409 | `upload_incomplete` | Complete called before all bytes arrived (`details.received_bytes/declared_bytes`) |
| 409 | `upload_not_open`, `upload_expired` | Completed/closed upload; link past its expiry (+10 min grace) |
| 403 | `invalid_signature`, `upload_expired` | Bad or expired PUT capability (uniform answer) |
| 413 | `too_large` | PUT body larger than declared |
| 416 | `range_not_satisfiable` | Bad `Range` |
| 503 | `storage_unavailable` | Storage down or misconfigured, or `MEDIA_SIGNING_KEY` missing. Drafts still work |
| 507 | `storage_full` | Disk full. Nothing kept, draft unchanged, the same upload can be completed later |

Worker rejection codes (on the upload's `error.code`): `type_mismatch`, `unsupported_type`,
`empty_file`, `image_corrupt`, `dimensions_invalid`, `dimensions_too_large`, `video_corrupt`,
`container_unsupported`, `no_video_stream`, `duration_unknown`, `duration_exceeds_limit`,
`processing_timeout`, `too_large`, `snapshot_mismatch`; temporary exhaustion gives `FAILED` with
`verification_unavailable`. Each has a fixed message and remedy (`media/messages.py`).

**PNG.** A file declared `image/png` whose bytes are PNG is converted to JPEG (quality 92, metadata
dropped, transparency flattened onto white). The asset records `converted_from: "image/png"`, notes
`converted_png_to_jpeg` and `transparency_flattened_white`, and keeps the original digest as
`source_sha256`. The editor shows "Converted from PNG to JPEG". A PNG **named or declared as JPEG** is
rejected (`type_mismatch`) with: "Rename it with a .png extension and upload it again. PNG images are
converted to JPEG automatically."

## Validation profiles (`local-demo-v1`, validator `verify-v1`)

Local demo limits, **not** Meta's published limits; nothing was checked against a provider version.
Dimensions are display dimensions (EXIF orientation and video rotation applied). Aspect = width/height.

| Format | Items | Images | Videos |
|---|---|---|---|
| `FEED_IMAGE` | 1 | width 320–8192 px; aspect 4:5–1.91:1 | not accepted |
| `CAROUSEL` | 2–`CAROUSEL_MAX_ITEMS` (10) | as feed | 3–60 s; aspect 4:5–1.91:1; longest side ≤ 1920; 23–60 fps |
| `REEL` | 1 | not accepted | 3–90 s; aspect 9:16–1:1; longest side ≤ 1920; 23–60 fps |
| `STORY` | 1 | aspect 1:2–2:1 | 1–60 s; aspect 1:2–2:1 |

Video: H.264 or HEVC; audio AAC or none; MP4/MOV only; at most 300 s is decoded. A composed draft is
`none` (no media), `incomplete` (savable, e.g. a 1-item carousel), `complete`, or `invalid` (refused
with the exact item and rule). Nothing is ever dropped, cropped, reordered or transcoded (except the
explicit PNG conversion above).

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `STORAGE_BACKEND` | `local` | `r2` requires every `R2_*` value; otherwise uploads answer 503. **No fallback** |
| `MEDIA_SIGNING_KEY` | — | ≥ 32 chars, must differ from `SESSION_SECRET`. Added by `scripts/bootstrap-env.sh` only if missing |
| `MEDIA_ROOT` | `/data/media` | Compose mounts the private volume `flipos_media` there (api and media-worker only) |
| `MEDIA_MAX_IMAGE_BYTES` / `MEDIA_MAX_VIDEO_BYTES` | 8 MiB / 100 MiB | Keep the video limit ≤ `proxyClientMaxBodySize` in `apps/web/next.config.ts` (101 MiB) |
| `MEDIA_MAX_PIXELS` | 40,000,000 | Decompression-bomb guard |
| `MEDIA_CLIENT_QUOTA_BYTES`, `MEDIA_MAX_OPEN_UPLOADS`, `MEDIA_UPLOADS_PER_MINUTE` | 1 GiB, 20, 30 | Per client / per session |
| `MEDIA_UPLOAD_TTL_SECONDS`, `MEDIA_COMPLETE_GRACE_SECONDS` | 900, 600 | |
| `MEDIA_PROBE_TIMEOUT_SECONDS`, `MEDIA_PROBE_MEMORY_MB`, `MEDIA_PROBE_CPU_SECONDS` | 30, 1024, 60 | Per parser process |
| `MEDIA_JOB_LEASE_SECONDS`, `MEDIA_JOB_MAX_ATTEMPTS` | 120, 3 | |
| `MEDIA_CLEANUP_GRACE_HOURS`, `MEDIA_CANCELLED_RETENTION_DAYS` | 24, 30 | |
| `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`, `R2_ENDPOINT` | empty | Placeholders only in `.env.example` |

`docker compose exec api flipos check-config` prints `media storage: backend=… status=ok|misconfigured|signing_key_missing|unavailable`
and the limits, never a key or endpoint secret.

### R2 (not verified live)

Setup, CORS and the test command: [deployment.md](deployment.md#3-cloudflare-r2).

The browser PUTs straight to R2 with a presigned URL that binds the method, key, `Content-Type`,
`Content-Length` and a 15-minute expiry (SigV4, `region=auto`, path style). The bucket must stay
private and needs CORS for the web origin, for example:

```json
[{"AllowedOrigins": ["https://app.example"], "AllowedMethods": ["PUT"],
  "AllowedHeaders": ["content-type"], "MaxAgeSeconds": 600}]
```

`ETag` is never used as a digest: the worker hashes the snapshot it reads. SDK error text is never
passed to clients or logs.

## The worker

`media-worker` Compose service runs `flipos media-worker`. It has no ports, sits only on the internal
`backend` network (database yes, internet no), a read-only root filesystem and source mount, a 512 MiB
`/tmp` tmpfs for scratch, `cap_drop: ALL`, `no-new-privileges`, 1.5 GiB memory, 1.5 CPUs, 128 pids.
Each parser runs as a separate process from a fixed argument array, with a minimal environment, its own
session, and `setrlimit` (address space, CPU, file size, 64 open files, no core); a timeout kills the
whole process group. ffmpeg decodes single-threaded (per-CPU threads hit the memory limit, see
progress.md). Out-of-memory or a killed parser is a **temporary** failure, never "corrupt media".

Jobs: `UPDATE … WHERE id = (SELECT … FOR UPDATE SKIP LOCKED LIMIT 1)` with a fresh lease token. No
database lock is held while bytes are read or parsed. Every write-back requires the same token, a
`RUNNING` job and a `VERIFYING` upload, so a worker whose lease was reclaimed changes nothing (and
deletes its own derived file). Temporary failures retry with backoff (2, 4 … 60 s) up to 3 attempts.

```bash
docker compose logs -f media-worker
docker compose restart media-worker      # safe at any time: unfinished jobs are reclaimed after the lease
```

## Cleanup

Dry run by default. Serialized with draft attachment by the same per-client lock, and every purge
re-checks references under that lock.

```bash
docker compose exec api flipos media-cleanup                         # report only
docker compose exec api flipos media-cleanup --apply                 # delete
docker compose exec api flipos media-cleanup --scope staging --scope snapshots --client acme-coffee-demo --grace-hours 48
```

Scopes: `uploads` (expire stale `ISSUED`), `staging` (bytes of closed uploads, interrupted `.part-`
files), `snapshots` (unreferenced snapshot/asset objects; skips any under a live lease), `orphans`
(`READY` assets older than the grace that no revision references → `PURGED`), `cancelled` (assets
used only by posts cancelled longer than the retention). A purged asset keeps its row (revisions are
immutable history); its preview is 404 and it cannot be attached again.

## Backup and restore (database and media together)

Back up the database **first**, then the media volume. Extra media files in a backup are harmless
(cleanup removes unreferenced ones); a database row whose bytes are missing is not.

```bash
mkdir -p backups && chmod 700 backups          # backups/ and *.dump are git-ignored
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > backups/flipos-db.dump
docker run --rm -v flipos-instagram_flipos_media:/data:ro -v "$PWD/backups:/backup" alpine \
  tar czf /backup/flipos-media.tgz -C /data .
```

Restore into the same stack (replaces current data; take a fresh backup first):

```bash
docker compose stop api media-worker web
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < backups/flipos-db.dump
docker run --rm -v flipos-instagram_flipos_media:/data -v "$PWD/backups:/backup:ro" alpine \
  sh -c 'find /data -mindepth 1 -delete && tar xzf /backup/flipos-media.tgz -C /data'
docker compose up -d
docker compose exec api flipos media-cleanup        # dry run: shows any drift between rows and bytes
```

## Migration 0003 and recovery

`0003_media_uploads` is additive: new `media_uploads` and `media_jobs`, new nullable columns (plus
`status` default `READY`, `notes` default `[]`) on `upload_assets`. Existing drafts, revisions, items,
connections and credentials are untouched (tested from a seeded 0002 database, and on the dev DB).
`flipos migrate` (the `migrate` service) applies it. Rollback: `alembic downgrade 0002` drops the two
tables and the new columns (upload attempts and verified metadata are lost; bytes stay on disk).
Prefer a forward fix (0004) or a restore from the backup above.

## Tests and demo

- API: `docker compose run --rm --no-deps -T api pytest -p no:cacheprovider` — media tests are
  `tests/integration/test_media_{flow,drafts,concurrency,delivery_and_logs}.py` and
  `tests/unit/test_media_units.py`. They use a throwaway database and a temporary media root, never the
  `flipos_media` volume, and generate synthetic media with Pillow and ffmpeg inside the container
  (`tests/support/media_fixtures.py`).
- Web: `docker compose run --rm --no-deps -T web sh -c "npx tsc --noEmit && npx vitest run && npm run build"`.
  `lib/media.test.ts` checks the client pre-check against `lib/fixtures/media-capabilities.json`, a copy
  of the server-generated `apps/api/tests/fixtures/media-capabilities.json`.
- Browser: `scripts/e2e-media.sh` builds an **isolated** stack (`-p flipos-e2e`, own volumes, no host
  ports), seeds it, runs the full demo in Playwright, restarts the stack, checks persistence, scans the
  logs for capabilities, and removes the isolated stack (`--keep` to inspect it).

Manual demo on the dev stack: open http://localhost:3000 → sign in → Acme → save a draft → open it →
Format "Carousel" → drop a JPEG and a short MP4 (watch "Uploading n%", then "Checking the file…",
then "Verified") → ↑/↓ to reorder → Save changes → reload; `docker compose restart` → reopen. Switch to
Birch: the Acme draft is "not found for this client". Drop a PNG renamed to `.jpg` to see the error.

## Known limitations

- Live R2 and provider fetching are unverified; the delivery contract is tested with a fake fetcher
  and the local signed endpoint only.
- Local delivery links (`/api/media/delivery/…?exp=&sig=`) are query-signed, as a provider fetch
  needs; uvicorn access lines redact them, but the Next dev server's own proxy error lines may print
  such a URL. Nothing uses delivery links yet.
- HEIC, WebP and GIF are refused, not converted. Only the declared-PNG conversion exists.
- Rate limits are in memory per process (P5 moves them).
- Previews of large videos stream through the API; there is no thumbnail or poster generation.
