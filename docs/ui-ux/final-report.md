# PublishFlow redesign: final report

Branch `feature/premium-ui-redesign`. Starting commit `dd683456d2808c21359197a3c7e5a2f2a0b1d949` (`main`). Last code commit `955c32a72bba1e645fc5aa3c6a41bcfd22546471`; this report is in the commit after it. Nothing was pushed, merged or deployed.

## A. Executive summary

The web app was redesigned as a "Premium Agency Workspace". Every screen was rebuilt: the shell, sign-in, overview, calendar, posts, composer, schedule, bulk import, connected accounts, team, a new preferences page, and new error and not-found pages. Light, Dark and System themes are built in.

The backend, the API contract, the dependencies, the authentication rules and the Meta integration are unchanged. The frontend still renders only what the server allows. Every existing browser suite that was run passes, plus a new shared UI suite (10 steps) and 96 unit tests (up from 37). Automated accessibility scans found nothing in 72 page scans.

## B. Mobbin research

62 desktop web screens were inspected through the Mobbin MCP server; see [mobbin-research.md](mobbin-research.md). No Mobbin image is stored in the repository. The design directions were rendered as local HTML pages in Chrome for comparison, because the Pencil design tool needed an open document. Six findings drove the design: the picture is the post, scope comes first, empty days are invitations, status needs words, diagnostics open on demand, and imports stop on errors.

## C. Design system

See [design-system.md](design-system.md). It has semantic `light-dark()` tokens and keeps violet for actions only, with five status tones that never mark a control. Type is Hanken Grotesk, self-hosted under the SIL OFL, on a 4 px grid. Motion is 150 to 220 ms and switched off under reduced motion. There is one icon set. The theme is applied before first paint, so there is no flash and no hydration difference, and it still works if storage is blocked. No UI library and no new dependency were added.

## D. Screen by screen

| Screen | Problems found | Improvements | Preserved | Limitations |
|---|---|---|---|---|
| Shell | Seven flat links; client select squeezed; header wrapped on phones; mode warning up to four times | Client switcher with role above grouped navigation; rail; phone drawer with focus trap; one mode note | Session, CSRF, expiry return, per-client remount | Preferences are per browser |
| Sign-in, invite | Plain form; no password visibility | Split layout with decorative week artwork; show password; single submission; clear invite errors | Password and Facebook sign-in, invite token in the fragment | Facebook paths not run (no credentials) |
| Overview | Four generic number cards | Seven-day media strip, later list, month counts as links, drafts, publishing service, get-started steps | Numbers equal the API (checked) | No engagement data: the API has none |
| Calendar | Month only, 28 px thumbnails, sideways scroll on phones | Month, week and agenda; large media; create on a day; keyboard grid; drawer with the real schedule panel | Server's local dates, zone switch, version checks | No drag to reschedule: it would bypass confirmation |
| Posts | Create form always on top; no search | Inline composer that grows; status tabs; search; grid or list | Load more, roles | Search covers loaded posts only (says so) |
| Composer | Save scrolled away; schedule under a tall preview | Editor, preview, schedule side by side; sticky save bar; order badges | Revision conflicts, unsaved warning, uploads, audio | Preview is approximate (says so) |
| Schedule | Dense text, internal words | Grouped by day with media; plain status; details on demand; pause in a panel | Approve, pause, dispatch detail | Approve and pause clicks not browser-tested |
| Bulk import | Three crowded steps, 960 px table | Five steps, drop zones, totals, row filters, confirm, receipt | One commit per key, receipt recovery | Format codes shown as the file wrote them |
| Accounts | Mixed colours, technical words | Account card, health in words, confirmed disconnect | Chooser, explicit selection, client isolation | |
| Team | Plain list | Role hint, confirmed removal | Server-side permissions | Invites need Facebook sign-in |
| Preferences | Did not exist | Theme cards and sidebar width | | |
| Errors, not found, empty | Did not exist or were bare | `Notice` pages; every list says what will appear and offers one action | | `global-error` not exercised |

## E. Visual evidence

Screenshots are git-ignored under `artifacts/ui-ux/` and contain only synthetic data:

- `before/`: the old screens at 1440 and 390 px
- `after/light/`, `after/dark/`: 17 routes at 1440×900
- `responsive/desktop/` (1920, 1366, 1280), `responsive/tablet/` (1024, 768), `responsive/mobile/` (430, 390, 360)
- `edge-cases/`: 18 states in light 1440 and dark 390
- `work/`: intermediate captures and contact sheets

## F. Engineering changes

52 files in `apps/web` (3,123 lines added, 1,411 removed) and 6 documents. New files: `error.tsx`, `global-error.tsx`, `not-found.tsx`, `settings/preferences`, `AuthLayout`, `Notice`, `ThemeMenu`, `lib/theme.ts`, `lib/nav.ts`, `lib/calendar.ts`, `lib/usePrefs.ts`, `lib/useRead.ts`, `lib/useUi.ts`, the font files with their licence, an icon, three unit test files and `e2e/shell-ui.e2e.mjs`. No change in `apps/api`, the Compose files, `package.json` or the lock file.

## G. Verification

See [verification.md](verification.md) for commands, numbers, failures on the way and what was not run.

| Check | Result |
|---|---|
| Type check | Pass |
| Unit tests | 96 passed, 0 failed |
| Production build | Pass |
| shell-ui, demo-ui, draft-ui, connect-ui, media-ui, schedule-ui | All pass |
| publish-ui | Not run |
| axe (WCAG 2.2 AA) | 72 scans, 0 findings |
| Pre-existing failures | None found |

Honest self-review, out of 10: shell 8, sign-in 8, overview 8, calendar 8, composer 7 (three columns are tight at 1280 px), posts 8, schedule 7 (still long when every detail is open), import 7, settings 8, dark theme 8. Overall 8.

## H. Production safety

No backend, environment, storage or infrastructure change. Live publishing was never enabled and no request went to Meta. Tests ran only on local synthetic stacks. No secrets were added to client code, and nothing reads new environment variables. Authorization is still enforced by the server: hidden controls are only a convenience. A temporary container and a temporary Compose project were created for testing and removed afterwards, with only their own volumes.

## I. Remaining work

- Run `scripts/e2e-publish.sh` and the Facebook sign-in and invite paths once Meta credentials and an isolated project are available.
- Exercise `global-error.tsx`, and the approve and pause clicks, in a browser.
- Test with a screen reader, and in Safari and Firefox.
- The composer's three columns are tight at 1280 px. A collapsible preview would help.
- The publish suite expects simulator port 8020, and the others expect web port 3000. Making these configurable would let them run beside other stacks.

## J. Deployment and rollback

**Local development**

```
scripts/bootstrap-env.sh          # once, creates .env
docker compose up -d              # development stack, http://localhost:3000
cd apps/web && npm ci && npm run typecheck && npm test && npm run build
```

Browser suites: `scripts/e2e-ui.sh`, `scripts/e2e-connect.sh`, `scripts/e2e-media.sh`, `scripts/e2e-schedule.sh`. Run `apps/web/e2e/shell-ui.e2e.mjs` with `WEB_URL`, `LOCAL_USER_EMAIL` and `LOCAL_USER_PASSWORD` set, against a stack with at least two clients.

**Checklist before merging**

1. Review the diff of `feature/premium-ui-redesign` against `main`.
2. `npm run typecheck`, `npm test` and `npm run build` in `apps/web`.
3. Run the browser suites on an isolated stack.
4. Look at the screenshots in light and dark.
5. Merge, then deploy the `web` service only.

**Railway:** only the `web` service changes (`railway up apps/web --path-as-root --service web`, see [railway.md](../instagram/railway.md)). Variables, storage, the database and the API stay as they are. No migration is needed.

**Themes:** nothing to configure. The default follows the device. Users choose Light or Dark in the top bar or under Preferences, and the choice is kept in their browser (`pf-theme`, `pf-nav`).

**Rollback:** redeploy the previous `web` image or commit. No data or schema depends on this change. A user's stored theme choice is ignored by the old version.
