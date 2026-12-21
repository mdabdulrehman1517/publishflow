# PublishFlow design system

Direction: **Premium Agency Workspace**. Calm, compact controls; client content is the most colourful thing on screen.

Sources of truth: [globals.css](../../apps/web/app/globals.css) (tokens, classes), [ui.tsx](../../apps/web/components/ui.tsx) (components), [theme.ts](../../apps/web/lib/theme.ts) (preferences).

## Principles

1. **Violet means action.** Primary buttons, links, selection and focus. It never marks a publication status.
2. **Status is dot plus words.** Five tones, never colour alone, never used for controls.
3. **Media leads.** Thumbnails are never tinted, filtered or recoloured by a theme.
4. **One surface.** The workspace is a single sheet. Groups are separated by space and hairlines; a panel is used only when something really is a separate object.
5. **Say what is true.** Simulated is labelled simulated. "Scheduled" is never shown as "published".

## Colour tokens

Each token is a `light-dark()` pair and is available as a Tailwind colour (`bg-surface`, `text-muted`).

| Group | Tokens | Use |
|---|---|---|
| Layers | `shell` `sunken` `surface` `raised` `overlay` | Behind the sheet, wells, the sheet, menus and dialogs, dialog backdrop |
| States | `hover` `selected` `skeleton` `disabled` | Interaction and loading |
| Lines | `line` `line-strong` `field` | Hairline, stronger line or button edge, control outline (3:1) |
| Text | `ink` `muted` `subtle` | Primary, secondary, tertiary (all at least 4.5:1) |
| Action | `brand` `brand-hover` `brand-ink` `on-brand` `focus` | Fill, hover, text and icons, text on fill, focus ring |
| Status | `neutral` `info` `ok` `warn` `bad`, each `-soft` `-ink` `-dot`; `bad-solid` | Pill fill, pill text, marker; destructive button |

| Publication state | Tone |
|---|---|
| Draft, cancelled | neutral |
| Scheduled, in progress | info |
| Published (or published in simulation) | ok |
| Needs approval, retrying, waiting for something | warn |
| Missed, blocked, failed, needs review | bad |

Contrast is enforced by `apps/web/lib/theme.test.ts`.

## Type, space, shape, motion

- **Typeface:** Hanken Grotesk (variable, SIL OFL), self-hosted in `app/fonts`. No request goes to a font service.
- **Scale:** 24/32 page heading (`.h1`), 15/24 section heading (`.h2`), 14/20 body, 13 control labels, 12/16 captions. Weights 400, 500, 600, 650, 700.
- **Space:** 4 px grid. Page gutters 16 px on phones, 28 px from 640 px.
- **Radius:** 6 pill, 8 small control, 10 control, 12 message, 16 panel and sheet.
- **Elevation:** `shadow-low` for selected tiles, `shadow-pop` for things above the page. Panels have a line, not a shadow.
- **Motion:** 150 ms for colour, 160 to 220 ms for dialogs. `prefers-reduced-motion` turns all of it off.
- **Targets:** 36 px controls (32 px small), 44 px on touch.

## Themes

Light, Dark or System. The choice is an attribute on `<html>` (`data-theme`); System is the absence of it, so CSS follows the device without script. A constant inline script applies the saved choice before first paint, so there is no flash and no hydration difference. If storage is blocked, the choice lasts until the page is closed. `color-scheme` makes native controls and scrollbars follow. A future Content-Security-Policy can allow the script by hash.

## Components

| Component | Notes |
|---|---|
| `.btn` with `-primary` `-ghost` `-danger` `-danger-solid` `-sm` `-icon` | One primary action per view |
| `IconButton` | Accessible name plus a visible tip on hover and focus |
| `.input` `.field` `.hint` | Native controls, visible labels |
| `Tag`, `StatusPill` | Dot plus words |
| `.seg` / `.tabs` | Views of the same data / filters with counts (`aria-pressed`) |
| `PostThumb` | Any size; falls back to an icon, or to the caption itself on large tiles |
| `ClientMark`, `PersonMark` | A client keeps the same colour everywhere |
| `Alert`, `AlertAction`, `EmptyState`, `Progress`, `.skeleton` | Feedback |
| `ConfirmDialog`, `dialog.drawer`, `dialog.modal`, `dialog.nav` | Native `<dialog>`: focus trap, Escape, inert page |
| `ThemeMenu` | Menu with arrow keys |
| `Notice` | A whole page with one message (not found, errors, cannot connect, no clients), under the brand mark |
| `AuthLayout` | Sign-in and invite: form column, decorative week artwork (hidden from assistive technology, below 1024 px not shown) |

Icons are one set: 24 px grid, 1.75 stroke, round joins, drawn in `ui.tsx`.

## Media

- Thumbnails and media tiles are **square**. A 4:5 frame was tried first; it cut the words off designed artwork, which agencies often post.
- Month-calendar banners are 2:1 and keep the top of the picture (`object-top`), where titles usually sit.
- Video is never downloaded for a list: it shows a video icon. An image that cannot be loaded falls back to the format icon.

## Layout

- Sidebar 248 px, or a 64 px rail with tips. Below 1024 px it becomes a drawer. Only one of them is ever in the page.
- Top bar 56 px: client / page, publishing mode, theme, Create post. On phones the sign-out button lives only in the drawer, so the page title has room.
- Every page starts at the same left edge (`.page`, max 1600 px, not centred).
- Headings break long words (`.h1`), so a long client name never widens the page.
- Breakpoints: 640, 768, 1024, 1280 px.

## Preferences

Theme (Light, Dark, System) and sidebar width (full or rail) are stored in this browser only, under `pf-theme` and `pf-nav`. They are not account settings. The preview pictures on the Preferences page use fixed colours, because CSS tokens are resolved once at the root and cannot show the other theme inside one page.

## Wording rules

- "Scheduled" for a saved time, "Published in simulation" for a simulator confirmation, "Published" only on a live server.
- Practice mode messages say "Nothing is sent to Instagram"; a live server says when the post is published.
- Counts use the singular for one ("1 hashtag").
- Errors name what failed ("Could not load the schedule") before the server's reason.
