# Implementation plan and checklist

Every route, shared component and workflow of `apps/web`, with what was done and how it was checked. "e2e" names the browser script under `apps/web/e2e/`; "axe" is the accessibility scan described in [verification.md](verification.md).

## Routes

| Route | Work | Checked by | State |
|---|---|---|---|
| `/` | Unchanged redirect to `/dashboard` | demo-ui | Done |
| `/login` | Split layout, password visibility, busy state, one request per attempt, error announced | shell-ui, demo-ui, axe | Done |
| `/invite` | Same layout; invalid, used and expired invites explained | axe, edge-case screenshots | Done (a valid invite needs Facebook sign-in: not run) |
| `/dashboard` | Seven-day media strip, later list, month counts as links, drafts, publishing service, get-started steps | demo-ui (numbers equal the API), axe, edge cases | Done |
| `/calendar` | Month, week, agenda; filters with counts; zone; create on a day; keyboard grid; post drawer | demo-ui, axe, screenshots at 9 widths | Done |
| `/drafts` | Inline composer, status tabs, search, grid or list, load more | demo-ui, draft-ui, shell-ui (viewer, failure), axe | Done |
| `/drafts/[id]` | Three columns: editor, preview, schedule; sticky save bar; locked note | demo-ui, draft-ui, media-ui, schedule-ui, axe | Done |
| `/schedule` | Grouped by day, publishing service panel, pause, approve, expandable details | demo-ui, schedule-ui, axe | Done |
| `/imports` | Five steps, drop zones, row list with filters, confirm, receipt, recovery after a lost answer | demo-ui, schedule-ui, axe | Done |
| `/settings/instagram` | Account card, chooser, health words, confirmed disconnect | connect-ui, demo-ui, axe | Done |
| `/settings/team` | Members, role hint, confirmed removal, invites | axe, screenshots | Done (invites need Facebook sign-in: not run) |
| `/settings/preferences` | New: theme cards, sidebar width | shell-ui, axe | Done |
| `not-found`, `error`, `global-error` | New pages | edge cases (not-found, error) | `global-error` not exercised in a browser |

## Shared components

| Component | Work | State |
|---|---|---|
| `AppShell` | Client switcher with role, grouped navigation, rail, phone drawer, top bar, practice-mode note, session expiry, one sidebar at a time | Done |
| `ui.tsx` | Icons, buttons, pills, thumbnails, alerts, empty states, dialogs, progress | Done |
| `ThemeMenu`, `theme.ts`, `usePrefs` | Light, Dark, System; no flash; other tabs follow; storage may be blocked | Done |
| `PostInspector` | Day list and post detail with the existing `SchedulePanel` | Done |
| `SchedulePanel`, `DispatchState` | Same rules, new layout and plain words | Done |
| `MediaPanel`, `InstagramPreview`, `AudioPanel`, `AudioSources` | Square tiles, order badge, move controls, honest preview note | Done |
| `InstagramPanel`, `TeamPanel`, `FacebookButton` | Settings rows, confirmations | Done |
| `AuthLayout`, `Notice` | New | Done |

## Workflows

| Workflow | Preserved behaviour | Checked by |
|---|---|---|
| Sign in, sign out, session expiry return | Return path, CSRF | demo-ui, shell-ui |
| Switch client | Per-client remount, late answers dropped | demo-ui, shell-ui |
| Create, edit and save a post | Revision conflict, unsaved-changes warning | draft-ui, demo-ui |
| Upload and order media | Verification, cancel, rejection reasons, order | media-ui |
| Schedule, reschedule, cancel | Destination confirmation, idempotency keys | demo-ui, schedule-ui |
| Import a month | One commit per key, receipt recovery, no duplicates | schedule-ui, demo-ui |
| Connect and disconnect Instagram (simulated) | Chooser, explicit selection, isolation between clients | connect-ui |
| Approve, pause | Server lists allowed actions | Rendered and axe-checked; approval click not run in a browser |
| Simulated publishing results | Simulation labels | demo-ui (published post locked and labelled); publish-ui not run |
