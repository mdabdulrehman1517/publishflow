# Verification

All checks ran on the local machine against synthetic data, never against production. Live publishing was off everywhere (`LIVE_PUBLISHING_ENABLED=false`, simulated or disabled provider). No Meta credentials were used.

## Environments used

| Name | What it is | Used for |
|---|---|---|
| `pf-redesign-dev` | A container I created: Next.js dev server on 127.0.0.1:3200 with the working tree, talking to the demo API | Type check, unit tests, hot reload. Removed at the end |
| `flipos-demo` | Existing isolated demo project (web 3100, API 8110, simulator 8021): simulated provider, simulated publishing, synthetic clients | Production build of the working tree, browser suites, screenshots, accessibility |
| `pf-redesign-e2e` | A throwaway Compose project I created with the same files and settings as the demo script, ports 3300/8130/8023, dispatch off, its own empty volumes | draft, connect, media and schedule suites, including a full restart. Removed with its volumes afterwards |

The existing `flipos-e2e` volumes were not used: the project's own scripts delete them first, and they were not mine to delete.

## Results

| Check | Command | Result | Passed | Failed | Skipped | Notes |
|---|---|---|---|---|---|---|
| Type check (baseline) | `npm run typecheck` | Pass | | | | Before any change |
| Unit tests (baseline) | `npm test` | Pass | 37 | 0 | 0 | 7 files |
| Type check (final) | `npm run typecheck` in `pf-redesign-dev` | Pass | | | | A first run after a cold start failed with "File '.next/dev/types/validator.ts' not found", and a second with "Cannot find module './routes.js'": Next had not yet generated route types. It passed once the dev server had built them |
| Unit tests (final) | `npm test` | Pass | 96 | 0 | 0 | 10 files |
| Production build | `npm run build` (demo web container start) | Pass | | | | Compiled, TypeScript passed, 14 static pages |
| Shared UI suite (new) | `node e2e/shell-ui.e2e.mjs` | Pass | 10 steps | 0 | 0 | Sign-in form, theme (system follow, override, no flash, other tab, blocked storage), keyboard, sidebar, phone drawer, no sideways scroll at 9 widths × 10 routes, failed request, viewer role, client switch |
| Demo suite | `node e2e/demo-ui.e2e.mjs` | Pass | 15 steps | 0 | 0 | Run twice, last on the final build |
| Draft suite | `draft-ui.e2e.mjs create`, then `check <id>` | Pass | 2 phases | 0 | 0 | Stale-tab conflict shown |
| Connect suite | `connect-ui.e2e.mjs` | Pass | 12 steps | 0 | 0 | First two runs failed at the consent step because the script expects simulator port 8020; my stack used 8023. The harness maps the port; no assertion changed |
| Media suite | `media-ui.e2e.mjs demo`, then `check` after a full stack restart | Pass | 11 + 1 | 0 | 0 | |
| Schedule suite | `schedule-ui.e2e.mjs demo`, then `check` after restart | Pass | 12 + 3 | 0 | 0 | Lost commit answer recovered, 31 posts, replay created none |
| Publish suite | `scripts/e2e-publish.sh` | Not run | | | 1 | Needs fault injection and its own isolated project; it was not adapted. Simulated published posts were checked on the demo stack instead |
| Accessibility | axe-core 4.x, WCAG 2.0/2.1/2.2 A and AA plus best practice, 18 routes | Pass | 72 page scans | 0 findings | | Light and dark, 1440×900 and 390×844 |
| Edge cases | Browser-side mocks (`edge.js` in the scratch harness) | Reviewed | 18 states × 2 | | | API failure, offline, no clients, viewer, long names, empty, loading, crash, invalid invite, missing post, not found |

Unit tests added in this branch cover theme initialisation, storage, system preference, contrast of every token pair, navigation and page titles, calendar keys and labels, status grouping and labels, search, editability, and time formatting.

## Suite changes, and why each is as strict as before

| File | Before | Now | Why |
|---|---|---|---|
| `demo-ui.e2e.mjs` | Expected "Saved as PENDING" | Expects "Scheduled in practice mode. Nothing is sent to Instagram." | The message was rewritten in plain words; the test still proves the save succeeded and nothing was published |
| `demo-ui.e2e.mjs` | Clicked a confirm button | Clicks "Yes, cancel it" in the alert dialog | Cancelling now uses a confirmation dialog |
| `demo-ui.e2e.mjs` | Clicked "Sign out" in the top bar at 390 px | Opens the drawer and clicks "Sign out" there | On phones the button lives in the drawer only |
| `schedule-ui.e2e.mjs` | `PENDING: N`, confirm button | `Scheduled: N`, "Yes, cancel it" | Same counts, plain label |
| `draft-ui.e2e.mjs` | Text "DRAFT", badge "Local-only" | `data-status="DRAFT"` plus "Draft"; "Simulation only" and "publishing disabled" | Checks the status code and the words |
| `connect-ui.e2e.mjs` | Text "DRAFT" | `data-status="DRAFT"` plus "Draft" | Same |

## Problems found by these checks and fixed

- Calendar posts had a label different from their visible text (axe). Fixed.
- Phones carried a hidden second sidebar with a second Sign out. Fixed.
- A long client name widened the phone page by 282 px. Fixed.
- The import result said "Scheduled" when nothing was created, and always said "nothing is sent" (wrong on a live server). Fixed.
- The empty overview said "Everything you wrote is scheduled" with no posts at all. Fixed.
- Status pills ran out of narrow week columns at 1024 px. Fixed.
- A post bound to an account that was connected again said "no longer connected". Now it asks to reschedule to confirm.

## Not verified

- `global-error.tsx` (needs a crash in the root layout).
- A valid invite and the Facebook sign-in: no Meta credentials.
- Approve and pause clicks, publish-ui.
- Screen-reader testing with a real screen reader: only automated checks and keyboard paths.
- Safari and Firefox: only installed Chrome was used.

## Changes made to the demo stack

Migration 0008 applied through its own migrate service; web, API and worker containers restarted; the simulated account @acme_roastery_sim reconnected; the suites created test posts (one cancelled smoke post per demo run), a 17-row import that changed nothing, and a few drafts. All data is synthetic. Posts scheduled before the reconnect now ask to be rescheduled to confirm the account.
