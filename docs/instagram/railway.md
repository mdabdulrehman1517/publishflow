# PublishFlow on Railway

For the person who runs the Railway project. Address: https://publishflow.up.railway.app

## What runs

| Service | Source | Start command | Purpose |
|---|---|---|---|
| `web` (public) | `apps/web` | from the image | the site; forwards `/api` to `api` |
| `api` | `apps/api` | `flipos start`, `FLIPOS_ROLE=api` | updates the database, then serves the API |
| `workers` | `apps/api` | `flipos start`, `FLIPOS_ROLE=workers` | media checks, audio, scheduling and publishing |
| `Postgres`, `Redis` | Railway | | data, and wake-up messages |
| `media` | Railway bucket | | photos, videos and music (private) |

Keep every service in **one region** and at **one replica**. The settings live on `api`; `workers` refers to them, so
change a value on `api` only, then redeploy both.

## Release a new version

From the project folder, signed in with `railway login`:

```bash
railway up apps/api --path-as-root --service api --detach
railway up apps/api --path-as-root --service workers --detach
railway up apps/web --path-as-root --service web --detach
```

To go back, open the service in Railway, then **Deployments > the earlier one > Rollback**. This does not undo database updates.

## Connect Instagram

1. Set up the Meta app as described in [live-meta.md](live-meta.md). The redirect address is
   `https://publishflow.up.railway.app/api/instagram/callback`.
2. In Railway open **api > Variables** and add `META_APP_ID` and `META_APP_SECRET`. Set `INSTAGRAM_PROVIDER_MODE=live`.
   Redeploy `api` and `workers`, then connect the account under **Connected Accounts**.
3. To publish for real, add the account's numeric id to `LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS`, set
   `LIVE_PUBLISHING_AUTHORIZATION=publish-to-approved-accounts`, `DISPATCH_ENABLED=true` and
   `LIVE_PUBLISHING_ENABLED=true`, and redeploy both. **From then on scheduled posts appear on Instagram.**

To stop publishing at once, set `LIVE_PUBLISHING_ENABLED=false` and redeploy both.

## Keep safe

- `.env.railway` on the computer that set this up holds the encryption keys and the first sign-in. It is git-ignored.
  Copy it to a password manager.
- `FIRST_ADMIN_*` only works while there is no user. Remove `FIRST_ADMIN_PASSWORD` from Railway after the first sign-in.
- Turn on backups for `Postgres` if your Railway plan offers them, and try one restore before relying on it.
