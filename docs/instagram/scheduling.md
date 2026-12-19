# Scheduling and monthly import (Prompt 4)

Local operator guide. **Simulation only · publishing disabled.** `PENDING` means *a saved schedule*:
no scheduler, sweep, queue, worker or Meta call exists in this phase, and nothing is ever sent. Live
publishing stays refused at startup (`LIVE_PUBLISHING_ENABLED=true` → the API will not start).

## What a schedule is

A schedule is one new immutable **revision** of a post plus one conditional update of the post row.
Earlier revisions are never changed. What is stored:

| Stored | Where | Meaning |
|---|---|---|
| exact revision | `scheduled_posts.scheduled_revision_no`, `current_revision_no` | the content that was validated |
| original wall time | `post_revisions.local_wall_time`, `tz_name` | as typed, in the IANA zone typed |
| resolved offset | `post_revisions.utc_offset_minutes` | the zone's offset at that wall time |
| UTC instant | `post_revisions.scheduled_at`, `scheduled_posts.scheduled_at` | what any later phase would act on |
| destination identity | `target_connection_id`, `target_environment`, `target_account_id` (opaque, `sim:…` locally), `target_connection_generation` | the account confirmed by the operator |
| schedule generation | `scheduled_posts.generation` | bumps on every schedule, edit, reorder, reschedule, cancel, withdraw, reject or unschedule |
| approval | `approved_revision_no`, `approved_generation`, approver, time | binds exactly one revision **and** one generation |
| import provenance | `external_id`, `import_batch_id`, `import_content_hash`, `imported_revision_no` | lets a re-import recognise its own rows |

## Who can do what

| Action | viewer | editor | approver | admin |
|---|---|---|---|---|
| read posts, schedule list, receipts, results | ✓ | ✓ | ✓ | ✓ |
| schedule (clients without review), reschedule, cancel, edit | | ✓ | | ✓ |
| submit for approval (review-required clients) | | ✓ | | ✓ |
| approve | | | ✓ | ✓ |
| import preview and commit | | ✓ | | ✓ |

Every write also needs the session cookie, the CSRF header and the client membership; another
client's ids answer 404. Import previews are visible only to the person who made them.

## Single post

API (all under `/api/clients/{client_id}`):

| Method and path | Body | Effect |
|---|---|---|
| `POST /drafts/{id}/schedule` | `expected_version`, `when`, `destination` | `DRAFT → PENDING` (clients without review only) |
| `POST /drafts/{id}/submit` | same | `DRAFT → AWAITING_APPROVAL` |
| `POST /drafts/{id}/approve` | `expected_version`, `revision_no` | `AWAITING_APPROVAL → PENDING`, rechecked at database time |
| `POST /drafts/{id}/reschedule` | same as schedule | new time; review-required clients go back to `AWAITING_APPROVAL` |
| `POST /drafts/{id}/cancel` | `expected_version` | `CANCELLED`; history and `external_id` kept |
| `GET /schedule?month=YYYY-MM&tz=Zone&status=&limit=&offset=` | | posts whose instant is in `[start, end)` |
| `GET /schedule?from=…Z&to=…Z` | | same with explicit instants |

`when` is `{local_date: "YYYY-MM-DD", local_time: "HH:MM", timezone: "Area/City", utc_offset?: "±HH:MM"}`.
`destination` is `{connection_id, connection_generation}`: the account the operator saw. If it is not
the client's current connected simulated account at that generation, the answer is 409
`target_changed`. The server never substitutes another account.

Editing a `PENDING` or `AWAITING_APPROVAL` post (caption, format, media or order) re-validates against
the **same** destination and generation, writes a new revision, bumps the generation and clears any
approval. If the edit would make the post invalid (for example a caption over 2,200 characters),
nothing is written and nothing is truncated. A different destination needs a new post.

## Time rules

* Resolved on the server with `zoneinfo`. Every accepted value round-trips: UTC → zone gives back the
  wall time that was typed.
* A wall time that does not exist (spring-forward gap, e.g. 2027-03-28 01:30 Europe/London) is
  **rejected** (`nonexistent_local_time`). It is never shifted.
* A wall time that happens twice (fall-back, e.g. 2027-10-31 01:30 Europe/London) needs `utc_offset`.
  `+01:00` gives 00:30Z and `+00:00` gives 01:30Z. Without one the answer is `ambiguous_local_time`
  and lists both.
* An offset the zone does not have at that time is `offset_mismatch`. Offsets beyond ±14:00 are
  `invalid_offset`. Bad dates (2027-02-29) are `invalid_date`. Unknown zones are `unknown_timezone`.
* The time must be at least `SCHEDULE_MIN_LEAD_SECONDS` (300) after **database** time, read after
  the locks are taken. It must also be within `SCHEDULE_MAX_HORIZON_DAYS` (400).
* A month is the half-open interval between local month starts in the display zone. 2027-01-01 00:15
  Asia/Kolkata is 2026-12-31 18:45Z: it is listed in January for Kolkata and in December for UTC. The
  display zone never moves the instant. A client zone change changes only the display.

## Destinations

Only an **explicitly connected simulated account** (`environment = simulated`, account id `sim:…`,
status `ACTIVE`, provider mode `simulated`) can receive a saved schedule. Rejected:

* the seed placeholder (`local-seed`): `not_connected` / `target_not_schedulable`;
* a live connection: `live_target_unsupported`;
* any account when the provider is `disabled`: `simulation_not_enabled`. Drafts still work.

The account's capabilities apply: a creator account without stories cannot take `STORY`.

## Dispatch eligibility (for Prompt 5)

`flipos_instagram/scheduling/eligibility.py` builds no worker. It answers one question: may this task
act on this post now? A task carries `(post_id, revision_no, schedule_generation,
connection_generation)`. It qualifies only if **all** of these hold:

* the post is `PENDING`;
* the generation matches;
* revision = current = scheduled;
* approval binds this revision and this generation, where review is required;
* the destination is the same connection, environment and account;
* `simulated` ⇔ the account id starts with `sim:`, so placeholders and simulated ids never qualify
  as live;
* the connection is `ACTIVE` with the same connection generation;
* live destinations need live publishing enabled;
* the post is due.

Any edit, reorder, reschedule, cancel or reconnect makes older tasks fail (`stale_generation`,
`stale_revision`, `connection_generation_changed`, …). Tests:
`tests/unit/test_scheduling_units.py::test_eligibility_predicate_rejects_every_stale_or_unsafe_task`
and `tests/integration/test_scheduling.py::test_approval_flow_and_edit_or_reorder_resets_approval_and_old_tasks`.

## Monthly CSV

Header, exactly (a UTF-8 BOM is allowed):

```
external_id,format,asset_names,caption,hashtags,local_date,local_time,timezone,utc_offset
```

| Column | Rule |
|---|---|
| `external_id` | 1–100 of `A-Z a-z 0-9 . _ : -`, starting with a letter or digit; unique in the file; unique per client + environment + account |
| `format` | `IMAGE`, `CAROUSEL`, `REELS` or `STORIES` |
| `asset_names` | file names separated by `|`, in display order; matched **only** within the files selected for this import; a path or URL is refused, never fetched |
| `caption`, `hashtags` | final text = caption, a blank line, then the tags (`#word`, separated by spaces); limits apply to that final text (2,200 characters, 30 hashtags) |
| `local_date`, `local_time`, `timezone`, `utc_offset` | as for a single post; an empty `timezone` uses the client zone (a warning says so) |

Read with Python's `csv` module, so quoted commas, quoted line breaks, `""` and Unicode survive. The
limits are `IMPORT_MAX_BYTES` (1 MiB), `IMPORT_MAX_ROWS` (400), `IMPORT_MAX_FIELD_CHARS` (4,000) and
`IMPORT_MAX_UPLOAD_SET` (500 files). Breaking one refuses the file (413 or 422) before anything is
stored. Nothing is truncated. Nothing is evaluated. A caption starting with `=`, `+`, `-` or `@` is
kept as text, with a warning. Exported CSVs (template, problems) prefix such cells with `'`.

Template: `GET /api/clients/{id}/imports/template.csv`.

## Preview → commit → receipt

| Method and path | Notes |
|---|---|
| `POST /imports/previews` | body `{csv_text, file_name?, asset_ids[], disambiguation?{name: asset_id}, external_ids?[]}`; **creates zero posts**; 201 with counts, destination, rows (first 100) |
| `GET /imports/previews/{id}?only=problems\|errors&limit=&offset=` | rows, paginated (creator only) |
| `GET /imports/previews/{id}/errors.csv` | every problem and warning, with the original cells and the fix (formula-safe) |
| `POST /imports/commits` | `Idempotency-Key` required; body `{preview_id, content_hash, destination}` |
| `GET /imports/batches?idempotency_key=…` | receipt recovery after a lost response |
| `GET /imports/batches/{id}` and `/records?outcome=&limit=&offset=` | receipt and per-row outcomes |

Each row shows its row and line number, problems (field, message, fix) and warnings. It also shows
the media in order, the local time with its offset, the UTC instant, the client-zone view, caption
counts and one outcome:

| Outcome | Meaning on commit |
|---|---|
| `create` | a new post (`PENDING`, or `AWAITING_APPROVAL` for review-required clients) |
| `unchanged` | an earlier import already holds this exact row (same id, content, media digests and time) and nobody changed it: left as is |
| `kept_cancelled` | that post was cancelled: it stays cancelled and is not recreated |
| `kept_edited` | that post was changed in FlipOS after import: the edits are kept, nothing is overwritten |
| `error` | blocks the commit, e.g. `missing_asset`, `ambiguous_asset_name` (with the candidate files), `existing_changed` (the id exists with other content: edit the post or use a new id) |
| `not_selected` | outside the `external_ids` subset; a different subset needs a new preview |

Warnings never block and never drop rows: `same_slot` (same minute as another row or an existing
post), `possible_duplicate` (same caption and media), `formula_like_text`, `client_timezone_used`.

The preview is a server-side snapshot bound to:

* the actor and the client;
* destination: environment, opaque account and connection generation;
* the approval policy and the client zone;
* validation versions;
* each row's canonical content, its ordered asset ids and digests, and its resolved instants;
* the selection.

While it is open (30 minutes) its assets are protected from cleanup. A new preview by the same person
supersedes the old one.

**Commit** takes the client lock and then checks:

* an existing batch under the key: the same request returns the original receipt (200,
  `Idempotent-Replayed: true`, even after the preview expired); a different request is 409
  `idempotency_key_reused`;
* the preview (row lock): open, not expired by database time, the confirmed `content_hash`;
* membership and role (share lock);
* the client's approval policy and zone;
* validation versions;
* the destination (row lock; same identity and generation as reviewed and as confirmed);
* assets (share locks; same digest, still verified);
* existing external ids (row locks; same classification);
* database time (every new post still far enough ahead).

Any difference refuses the whole commit with 409 `preview_stale` and a `reason`, such as
`asset_changed`, `permission_changed`, `time_passed`, `destination_changed`, `rows_changed` or
`preview_expired`. Nothing is written in that case. Otherwise the receipt (`import_batches`), the row
outcomes (`import_records`), the posts, their first revisions, their ordered media and the audit
entries are written in **one** transaction. `import_batches` and `import_records` are append-only (DB
trigger). Competing commits for one client run one at a time. If the preview is already committed
under another key, the second commit gets 409 `preview_committed` with the receipt id. No external call
happens anywhere in this path.

Re-importing the same file, even with freshly re-uploaded copies of the same files (new asset ids,
same bytes), gives all-`unchanged` rows.

## Web

* Draft page: a **Schedule** panel (date, time, IANA zone, offset choice when the time is ambiguous,
  explicit destination confirmation). It has Schedule or Submit for approval, Reschedule, Cancel post
  and Approve revision N. Saved schedules stay editable; the server resets approval.
* **Import month** (`/imports`): template download; CSV and media file inputs (each file its own
  upload, 3 at a time, with progress); the preview table with problems and fixes; per-row correction
  (edit cells, then preview again); a choice between identically named files; the problems CSV; the
  destination and count confirmation; one commit. The commit key is kept in `sessionStorage` per client
  until a receipt is seen. After a lost answer or a reload, the page asks for the receipt with that key
  ("Check result" / automatic on load) instead of committing again.
* **Schedule** (`/schedule`): a month list (no calendar grid until Prompt 7) with display zone and
  status filters, counts by status, pagination, and approve actions.
* Every page shows "Simulation only · publishing disabled". A client switch remounts these pages, so
  their state is cleared; late responses are ignored.

## Running it locally

```bash
# simulated provider for the dev stack (restore disabled mode afterwards, see below)
INSTAGRAM_PROVIDER_MODE=simulated docker compose --profile sim up -d
# http://localhost:3000 → Acme → Instagram → Connect simulated account → Avery → @acme_roastery_sim
# → Import month → template → choose CSV + files → Preview → fix → confirm → Schedule list
docker compose --profile sim stop meta-sim && docker compose up -d   # back to INSTAGRAM_PROVIDER_MODE from .env

scripts/e2e-schedule.sh      # the whole demo in a real browser, on an isolated stack, next month's fixtures
```

## Known limits

* No dispatch: nothing ever leaves `PENDING`; the eligibility predicate is tested but unused.
* No calendar grid (Prompt 7). No bulk edit of committed rows.
* An `unchanged` row requires the same media **bytes** (digests). Visually identical but re-encoded
  files count as changed (`existing_changed`).
* Import endpoints have no rate limit of their own beyond the size limits. Previews are stored as JSON
  (≤ 400 rows) and are not purged automatically yet; expired and superseded previews only stop holding
  assets.
* All limits above are local defaults, not Meta facts.
