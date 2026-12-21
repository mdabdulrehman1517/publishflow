# Real Instagram accounts through Meta

For the person who owns the company's Meta app, and for whoever verifies the first real post.

**Status on 2026-12-21: built and tested against a mock of Meta's API only. No real Meta app, account or post has been
used.** The checklist at the end is what remains.

## Requirements

- A Meta app of type **Business** with the **Facebook Login** product (or Facebook Login for Business).
- Each Instagram account is a **professional** account (Business or Creator) linked to a **Facebook Page**.
- The person who connects can manage that Page.

## Set up the Meta app

1. Open the app at developers.facebook.com. Under **App settings > Basic**, copy the App ID and App secret into
   `META_APP_ID` and `META_APP_SECRET` on the server. Add the site's domain under **App domains**.
2. Under **Facebook Login > Settings**, switch on **Client OAuth login**, **Web OAuth login**, **Enforce HTTPS** and
   **Strict mode**. Add this exact redirect address:

   ```
   https://<your domain>/api/instagram/callback
   ```

   `flipos config-check` prints the address the server uses.
3. Under **Settings > Advanced**, switch on **Require app secret**. The server signs every call with it.
4. The app asks for these four permissions:

   | Permission | Why |
   |---|---|
   | `instagram_basic` | read the account's name and type |
   | `instagram_content_publish` | create and publish posts |
   | `pages_show_list` | list the Pages the person manages |
   | `pages_read_engagement` | read the Instagram account linked to a Page |

5. While the app is in **development mode**, only people with a role in the app can connect. That is enough for the test
   account. For accounts of other people, request **Advanced access** for the four permissions through **App Review** and
   complete **Business verification**. This takes Meta some time, so start early.

## How connecting works

The browser goes to Meta and returns with a one-time code. The server checks that the answer belongs to the same sign-in
and client, exchanges the code, and confirms that the token belongs to this app and has all four permissions. The person
then picks the account. Tokens are stored encrypted and never reach the browser or the logs. A daily sign-in is not
needed; when access is revoked, the account shows "Reconnect required" and its posts wait.

## What is published

| Format | Rules applied before scheduling |
|---|---|
| Image | JPEG (PNG is converted), up to 8 MB, 320 to 1440 px wide, ratio 4:5 to 1.91:1 |
| Carousel | 2 to 10 items by default (`CAROUSEL_MAX_ITEMS`; Meta documents 20) |
| Reel | MP4 or MOV, 3 seconds to 15 minutes, H.264 or HEVC, AAC sound |
| Story | image or video up to 60 seconds; Business accounts only, off until `INSTAGRAM_STORIES_ENABLED=true` |

The container is created before the due time and published at the due time. The account's publishing quota is read from
Meta before each post. The post becomes "Published" only after Meta returns the media id.

**One request, never repeated.** If the answer to a publish request is lost or unclear, the post becomes "Needs review:
outcome unknown". The server then only reads Meta's status. It never sends the request a second time.

## Known limits

- Meta's documentation gives two numbers for posts per 24 hours (50 and 100). The server uses the number Meta returns
  for the account.
- `PUBLISH_GRAPH_VERSION=v27.0` has to be confirmed with the company's app: Meta's changelog listed v26.0 as the newest when
  this was written. Change it to a version the app dashboard offers if `meta-check` fails.
- Videos are uploaded as they are. An MP4 whose index is at the end of the file may be refused by Meta; export it with
  "fast start", or use **Audio > Create preview**, which writes the file correctly.
- Meta sends no webhook here. The connection is checked every 30 minutes and before each post.

## Live verification checklist

Use a test account. Write down the date, the media id and the link for each line.

- [ ] `config-check --require live` reports nothing missing
- [ ] `r2-check` passes, and an upload from the browser works (CORS)
- [ ] `meta-check` passes with the chosen Graph version
- [ ] Connecting shows Meta's own consent page and returns to the site
- [ ] Refusing a permission connects nothing and explains why
- [ ] The Page and the linked Instagram account are listed; the right one is connected
- [ ] The quota is shown by Meta and accepted by the server
- [ ] A Feed image is published at its time; media id recorded, post opened on Instagram
- [ ] A Reel is published, with sound
- [ ] A Reel with music added in PublishFlow plays the music on Instagram
- [ ] A carousel keeps its order
- [ ] A Story is published (Business account, after `INSTAGRAM_STORIES_ENABLED=true`)
- [ ] An account that is not on the approved list cannot be scheduled
- [ ] `LIVE_PUBLISHING_ENABLED=false` stops a scheduled post
- [ ] Removing the app in Facebook settings leads to "Reconnect required"
- [ ] Optional: Instagram audio search and one Reel with it ([audio.md](audio.md#instagrams-own-audio))
