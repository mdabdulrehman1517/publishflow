# Production deployment

To use Railway instead of your own server, see [railway.md](railway.md).

For the person who puts PublishFlow on a server. Real publishing stays off until step 7.

| Stage | What works | Credentials needed |
|---|---|---|
| Steps 1 to 4 | The site runs over HTTPS. People can sign in and write posts. | Cloudflare R2 |
| Steps 5 and 6 | Real Instagram accounts can be connected. Nothing is published. | Meta app |
| Step 7 | Scheduled posts are published to the approved accounts. | Your explicit authorization |

## What runs

`compose.production.yaml` starts these services from built images. It does not mount source code.

| Service | Networks | Purpose |
|---|---|---|
| `proxy` (Caddy) | public ports 80 and 443 | HTTPS certificate, sends `/api` to the API and the rest to the web app |
| `web` | internal | Next.js production server |
| `migrate` | internal | updates the database once, then exits; everything else waits for it |
| `api` | internal, outbound | FastAPI |
| `media-worker` | internal, outbound | checks uploads and mixes audio with FFmpeg |
| `dispatch-sweeper`, `dispatch-relay` | internal | find due posts and queue the work |
| `dispatch-watchdog` | internal, outbound | recovery and connection checks |
| `dispatch-worker` | internal, outbound | Celery worker that talks to Instagram |
| `db`, `redis` | internal | no public port and no internet access |

"Outbound" services can reach the whole internet at network level. The application itself only calls Meta's fixed
addresses and your R2 endpoint, and never fetches an address that a user typed. If your policy needs a domain
allow-list, enforce it in the server's or the cloud provider's firewall: allow `graph.facebook.com`,
`*.r2.cloudflarestorage.com` and what Caddy needs for certificates.

## 1. Server and DNS

- A Linux server with Docker Engine and Compose v2.20 or newer, at least 4 GB of memory (8 GB is comfortable) and 40 GB of disk.
- Point the domain's A/AAAA record to the server. Open only ports 80 and 443, plus SSH for administration.
- Get the code onto the server and open a shell in its folder.

## 2. Settings

```bash
scripts/bootstrap-env.sh --production publish.example.com
```

This writes `.env.production` with new random secrets. It is git-ignored and never copied into an image. Keep a copy
in your password manager: without `TOKEN_ENCRYPTION_KEYS` the stored Instagram connections cannot be read again.

Edit the file on the server and fill in section 4 (Cloudflare R2). Fill in section 5 (Meta) now or in step 5.
Never put these values in a chat, a ticket or the repository.

## 3. Cloudflare R2

1. In the Cloudflare dashboard open **R2** and create one bucket. Keep it private: no public access and no public
   `r2.dev` address.
2. Copy the **Account ID** from the R2 overview into `R2_ACCOUNT_ID`, and the bucket name into `R2_BUCKET`.
3. Under **Manage API tokens** create a token with **Object Read & Write**, limited to this bucket. Copy its access key
   id and secret into `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY`.
4. Only for a bucket with a jurisdiction (EU, for example), set `R2_ENDPOINT` to its S3 address.
5. Browser uploads need a CORS rule. Print it, then paste it under **bucket > Settings > CORS policy**:

```bash
scripts/production.sh flipos r2-cors
```

6. Test the bucket. This uploads, reads and deletes one tiny temporary object:

```bash
scripts/production.sh flipos r2-check
```

Files are stored under a path that contains the client's id. The browser gets a signed upload link that is valid for 15
minutes, one path, one type and one exact size. Instagram gets a signed read link that is valid for one hour
(`MEDIA_DELIVERY_TTL_SECONDS`).

Do not add a lifecycle rule that deletes objects. Unused files are listed by `flipos media-cleanup` and deleted by
`flipos media-cleanup --apply`; run it once a week.

## 4. Start and create the first administrator

```bash
scripts/production.sh check       # lists what is missing, by name; shows no values and contacts nobody
scripts/production.sh deploy      # builds, backs up, updates the database, starts, waits until healthy
scripts/production.sh flipos create-client --slug acme --name "Acme" --timezone Asia/Kolkata --requires-approval
scripts/production.sh flipos create-admin --email you@example.com --name "Your Name" --client acme
```

`create-admin` asks for the password without showing it. There is no sign-up page and no default login. Open
`https://<your domain>` and sign in.

## 5. Connect Meta

Follow [live-meta.md](live-meta.md). Then set `INSTAGRAM_PROVIDER_MODE=live` with `META_APP_ID` and `META_APP_SECRET`:

```bash
scripts/production.sh deploy
scripts/production.sh flipos meta-check     # asks Meta whether the app id and secret are valid
```

## 6. Connect the Instagram accounts

Sign in, open **Connected accounts** and choose **Connect**. Do this once per client. Nothing is published.

## 7. Switch on real publishing

Do this only when the account owner has agreed, and start with a test account.

```ini
LIVE_PUBLISHING_ENABLED=true
LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS=<numeric Instagram account id>
LIVE_PUBLISHING_AUTHORIZATION=publish-to-approved-accounts
DISPATCH_ENABLED=true
```

The numeric id of a connected account:

```bash
echo "select display_username, provider_account_id from instagram_connections where status = 'ACTIVE'" |
  docker compose --env-file .env.production -f compose.production.yaml exec -T db psql -U flipos -d flipos

scripts/production.sh check --require live
scripts/production.sh deploy
```

Then work through the [live verification checklist](live-meta.md#live-verification-checklist).

**Emergency stop:** set `LIVE_PUBLISHING_ENABLED=false` and run `scripts/production.sh deploy`. To pause at once without a
restart, run `scripts/production.sh flipos dispatch-pause --global` (undo it with
`dispatch-resume --global`). A request that already left cannot be recalled.

## Daily operation

| Task | Command |
|---|---|
| Health | `scripts/production.sh status` |
| Logs | `scripts/production.sh logs dispatch-worker` |
| Backlog and component state | `scripts/production.sh flipos dispatch-status` |
| Backup | `scripts/production.sh backup`, for example daily from cron; copy `backups/` off the server |
| Restore | `scripts/production.sh restore backups/<file>.dump` |
| Update | set a new `RELEASE_TAG`, get the new code, `scripts/production.sh deploy` |
| Roll back | `scripts/production.sh rollback <previous tag>` |
| Stop | `scripts/production.sh stop` (data is kept) |

- **Logs** leave out tokens, signed links, sign-in codes and request addresses. Caddy writes no access log.
- **Stopping** gives a worker up to 270 seconds to finish a request it has started. If the outcome is unknown, the
  post is marked "needs review" and is never sent again automatically.
- **A rollback** runs older images on the current database. Updates only add to the database, but an older release that
  expects an earlier database version keeps its dispatcher idle until you update again or restore the backup.
- **After a restore**, posts published since the backup look unpublished. Check Instagram before switching publishing
  back on. The restore command leaves the services stopped for this reason.
- **Rotating a key:** change the R2 or Meta secret in `.env.production` and run `deploy`. For token encryption keys see
  [connections.md](connections.md#token-encryption-keys).
