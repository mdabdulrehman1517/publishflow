# Phase 0: audit of the existing frontend

Branch `feature/premium-ui-redesign`, from `dd683456` on `main`. The tree was clean and there were no stashes.

## Architecture found

- `apps/web`: Next.js 16.5.3 (App Router), React 19.3.1, Tailwind CSS 4.3.5, TypeScript 5.9.3, Vitest 5.1.2. No UI library, no ESLint.
- `apps/api`: FastAPI, PostgreSQL 17, Redis, Celery. The browser calls only same-origin `/api/*`; `next.config.ts` proxies to `API_INTERNAL_URL`.
- Pages are client components inside `AppShell`, which reads the session, holds the CSRF token and offers `useApp()`.
- The server decides what is allowed (`allowed_actions`, `dispatch.allowed`); the frontend only renders it.

## Routes and workflows

| Route | Purpose |
|---|---|
| `/` | Redirect to `/dashboard` |
| `/login`, `/invite` | Password or Facebook sign-in; accept an invite (token in the URL fragment) |
| `/dashboard` | Month counts, upcoming, drafts, connection, dispatcher health |
| `/calendar` | Month grid, status filters, time zone, post drawer |
| `/drafts`, `/drafts/[id]` | Create and list posts; composer (caption, media, audio, preview, schedule) |
| `/schedule` | Month list with dispatch detail, approve, pause/resume |
| `/imports` | CSV and media import: preview, correct, commit once, recover the receipt |
| `/settings/instagram`, `/settings/team` | Connect an account; members, invites, Facebook link |

There was no error, not-found or preferences page.

## Baseline checks (before any change)

| Check | Result |
|---|---|
| `npm run typecheck` (in the demo web container) | Pass |
| `npm test` (same container) | 7 files, 37 tests, all pass |
| Host `tsc` / `vitest` | Could not run: `apps/web/node_modules` on the host is incomplete. Not a test failure |
| Baseline screenshots | `artifacts/ui-ux/before/` (git-ignored). The demo web build was older than the source, so `/settings/team` and `/invite` returned 404 there and have no true "before" picture |

The verification stack is the local Compose project `flipos-demo`: `INSTAGRAM_PROVIDER_MODE=simulated`, `LIVE_PUBLISHING_ENABLED=false`, local storage, synthetic data.

## Problems found

**Hierarchy and navigation**
- Seven flat navigation items; no grouping between planning, creating and managing.
- The client switcher is a plain select squeezed between a badge, the user and Sign out. For an agency it is the most important control.
- Two titles on most pages (header and page heading) with different wording; some pages have no `h1`.
- On a phone the header wraps to several rows and the navigation is a sideways scroller.

**Repetition and language**
- The practice-mode warning appears up to four times on one page.
- Internal words reach users: `PENDING`, "connection generation", raw UTC strings, step names, heartbeats.
- Dispatcher parts show "last seen 1 s ago" beside a red dot. The real reason (for example an unfinished database update) is in the API response and is not shown.

**Screens**
- Dashboard: four generic number cards that lead nowhere; content thumbnails are 44 px.
- Calendar: month only; 28 px thumbnails; no way to create on a date; a phone gets a sideways scroll.
- Posts: the create form always takes the top of the page; no search; no visual view.
- Composer: Save scrolls out of reach; schedule sits under a tall preview; reorder uses text arrows.
- Schedule: dense text without pictures; time zone is a free-text field.
- Import: three crowded steps; the table needs 960 px.

**Visual system**
- Light only. Colours are literal `zinc/teal/emerald/amber/red/sky` classes; "connected" is teal in one place and emerald in another.
- Inter is named but never loaded, so the font differs per computer.
- Default browser progress bars, checkboxes and selects. No password visibility control.

## Behaviour that must survive

Stale-response guards, per-client remounting, 20 s refresh, idempotency keys, CSRF, revision conflicts, the unsaved-changes warning, upload cancel/retry, receipt recovery, session-expiry return path, and the `data-testid` and accessible names the e2e scripts use.
