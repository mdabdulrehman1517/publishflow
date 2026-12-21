# Phase 1: Mobbin research

Done through the Mobbin MCP server on desktop web screens. Every screen in the table was **visually inspected** from the preview image the server returned. No Mobbin image is stored in this repository; use the links. Patterns were studied, not copied.

Also read: the saved collection "FlipOS design system" (its own note says "Patterns only, never their look"), and three of the eight screens in [HubSpot's account connection flow](https://mobbin.com/flows/98887df4-5a03-4138-8add-a7d3aef603d6).

**Gaps.** Searches naming Planable, Metricool and SocialBee returned other products, so nothing here claims to describe them. For Sprout Social only a marketing section was seen. Notion, Framer, Webflow, Figma, GitHub, Dropbox and Raycast were not studied.

| # | Product | Screen | Inspected | Pattern | Strength | Weakness | Applies to | Adopt | Avoid |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Later | [Week planner](https://mobbin.com/screens/8928bc82-25b1-44df-92ea-c1745d3e975d) | Yes | Time grid with media on slots | Media is the event | Dense chrome around it | Calendar | Pictures identify posts | Competing toolbars |
| 2 | Later | [Week planner with media drawer](https://mobbin.com/screens/7fb61612-cb90-40bb-968d-7bb1989ca12a) | Yes | Media source beside the week | Fast drag planning | Needs a media library API | Calendar | Week as a first-class view | Drag without a safe API |
| 3 | Later | [Post editor with schedule bar](https://mobbin.com/screens/07027ffe-3c3f-41cc-9eee-692de0d247ae) | Yes | Date and submit always visible | Clear final action | Long optional list | Composer | Persistent action bar | Unfocused extras |
| 4 | Buffer | [Week calendar](https://mobbin.com/screens/d064970a-0daa-460d-ab40-2ad1e47cc25a) | Yes | Slots per day | Reads quickly | Small media | Calendar | Quiet grid lines | Tiny thumbnails |
| 5 | Buffer | [Month with post popover](https://mobbin.com/screens/64b00d52-af5f-4e5b-9f4d-c6a5d5a22117) | Yes | Post detail over the grid | Keeps context | Popover hides days | Calendar | Preview without leaving | Covering neighbours |
| 6 | Buffer | [Composer with preview](https://mobbin.com/screens/24370d2b-c8ce-46bc-9434-99c2c630c594) | Yes | Editor left, preview right | Immediate feedback | Modal limits height | Composer | Side-by-side preview | Editing in a modal |
| 7 | Buffer | [Create post, Instagram](https://mobbin.com/screens/ee1bbf27-a9ba-46d0-b61c-4aa2e018fe19) | Yes | Media tiles and add tile | Add sits with the items | Crowded footer | Composer | Add tile in the media row | Too many footer controls |
| 8 | Typefully | [Planner with empty slots](https://mobbin.com/screens/a5ea586a-5596-4cd4-a7a6-7afd4fdda5bf) | Yes | Empty slots are visible | Gaps become actions | Text-first | Dashboard | Empty day is an invitation | Text-only posts |
| 9 | Cofounder | [Marketing calendar](https://mobbin.com/screens/ece86dd0-5791-4e7e-a8e8-9df58ed5279c) | Yes | Dashboard led by a calendar | Work before numbers | Busy accents | Dashboard | Lead with the plan | Decorative colour |
| 10 | Hootsuite | [Week cards with status](https://mobbin.com/screens/fcb9a7cc-9ae1-4ee7-87b6-acf74e33e7c7) | Yes | Status on each card | State is explicit | Heavy cards | Calendar | Status in words | Card inside card |
| 11 | Hootsuite | [List grouped by day](https://mobbin.com/screens/a7fce7a6-32e4-4886-9f7e-32794fcf72f8) | Yes | Agenda with large media | Easy to scan | Low density | Schedule, agenda | Group by day | Oversized rows |
| 12 | Hootsuite | [Sign in](https://mobbin.com/screens/52b90ae6-09ee-498e-97de-fd109653be90) | Yes | Form left, promotion right | Clear form | Promotion dominates | Login | Split layout | Advertising to customers |
| 13 | Adobe Express | [Month and filter popover](https://mobbin.com/screens/f90999e7-48e7-4ef5-ad34-c028e0d6c551) | Yes | Filters on demand | Clean grid | Hidden state | Calendar | Quiet toolbar | Hiding active filters |
| 14 | Adobe Express | [Share to social](https://mobbin.com/screens/d6288959-cac7-4d3c-815c-68e2334cdea4) | Yes | Schedule inside composer | One flow | Error text far from field | Composer | Schedule beside content | Distant errors |
| 15 | Aboard | [Content cards](https://mobbin.com/screens/f65eec84-b4ab-4280-9d61-c5510f508f3d) | Yes | Cards per item | Flexible | Media missing | Posts | Grid view | Repeated empty cards |
| 16 | Aboard | [Stacks by status](https://mobbin.com/screens/75d97797-33fd-4200-91d7-aaee05c1d331) | Yes | Status columns | Pipeline visible | Wide | Posts | Counts by status | Sideways scrolling |
| 17 | Canva | [Content planner](https://mobbin.com/screens/6aca94ef-abb6-46e9-9ac9-00927e66bcfc) | Yes | Create from a date | Direct | Promo strip | Calendar | Create on the day | Promotions above work |
| 18 | Semrush | [Social poster calendar](https://mobbin.com/screens/77758df0-1ce1-479e-88d0-4d4fe058067d) | Yes | Selected day pane | Day detail | Banner stack | Calendar | Day detail | Stacked banners |
| 19 | Semrush | [Composer beside calendar](https://mobbin.com/screens/95734190-7126-482a-8e81-9a2d93849174) | Yes | Date picked in context | Shows gaps | Cramped picker | Composer | Schedule panel in view | Tiny time lists |
| 20 | YouTube | [Schedule a post](https://mobbin.com/screens/201b8842-92ee-4f30-a941-d971ed2d6f2e) | Yes | Simple date and time | Low effort | Zone unclear | Composer | Plain fields | Hidden time zone |
| 21 | HubSpot | [Social composer](https://mobbin.com/screens/051f4daf-cf58-414f-9dec-1738c2ce045d) | Yes | Preview column | Labelled approximate | Old styling | Composer | Honest preview note | Dense labels |
| 22 | HubSpot | [Create social posts](https://mobbin.com/screens/6cea4310-2f1c-4ff8-8b4a-13ade8a60ee9) | Yes | Date and zone together | Zone is explicit | Many panels | Composer | Zone near the time | Floating toolbars |
| 23 | TikTok Studio | [Schedule settings](https://mobbin.com/screens/02111095-6321-490a-ae59-7110ab85ae3b) | Yes | Checks before submit | Prevents failures | Long page | Composer | Show media checks | Primary far below |
| 24 | Attio | [Record and timeline](https://mobbin.com/screens/f5a0eb36-47fe-4f4d-9bd6-d4d1b11a8ef5) | Yes | Facts and history | Calm density | Narrow type | Post drawer | Detail with history | Tiny text |
| 25 | ElevenLabs | [Settings rows](https://mobbin.com/screens/017cddb8-d2d2-4e92-a187-4ead3da9f4eb) | Yes | Label left, control right | Scannable | Wide gap | Settings | Setting rows | Card per setting |
| 26 | Braintrust | [Project switcher](https://mobbin.com/screens/bfa1ccd9-b5d6-4159-a207-6db65cb7b350) | Yes | Switcher at the top | Scope first | Search needed late | Shell | Scope above navigation | Hidden scope |
| 27 | Mercury | [Queue and detail pane](https://mobbin.com/screens/acd32944-7f4b-445f-a510-5a7750b11a19) | Yes | Rows open detail | Fast review | Needs width | Schedule | Row with expandable detail | Leaving the list |
| 28 | Plane | [Split intake](https://mobbin.com/screens/8fc2f1e4-16c1-414b-9cfd-abe902a74c9d) | Yes | List and detail | Triage | Dense | Attention queue | Queue first | Small targets |
| 29 | OpenAI Platform | [Usage, dark](https://mobbin.com/screens/b781c7ac-618d-4946-9ef2-808f6f933d71) | Yes | Layered neutral greys | Readable dark | Flat accents | Dark theme | Lighter means higher | Pure black |
| 30 | Pipedrive | [Board, dark](https://mobbin.com/screens/f43e48bf-9215-4412-99d2-d9b3e98e4140) | Yes | Soft dark surfaces | Low glare | Muted status | Dark theme | Tinted status fills | Low-contrast text |
| 31 | Plain | [Inbox, dark](https://mobbin.com/screens/e892500e-f820-4e3e-af83-973bf50ed22e) | Yes | Inset panel on darker shell | Clear layers | Many panes | Shell | Inset work sheet | Too many panes |
| 32 | Lovable | [KPI dashboard, dark](https://mobbin.com/screens/ad361de1-19e5-4115-b654-876e0d8c06a8) | Yes | Number cards | Familiar | Generic | None | None | Equal number cards |
| 33 | Sweatpals | [Events, dark](https://mobbin.com/screens/dce724f7-c1f5-4167-b6c9-1459641c39e6) | Yes | Pure black | High contrast | Harsh | None | None | Pure black surfaces |
| 34 | Linear | [Workspace menu](https://mobbin.com/screens/e8fe60b4-6db4-4485-99b8-3395d69ea7db) | Yes | Quiet grouped sidebar | Focus | Icon-only actions | Shell | Grouped navigation | Unlabelled icons |
| 35 | Snowflake | [Account switcher](https://mobbin.com/screens/5c0f4ccd-3e72-45b0-b84b-980e02c80c10) | Yes | Role with the account | Shows permission | Technical | Shell | Show the role | Technical ids |
| 36 | Vercel | [Deployments](https://mobbin.com/screens/b95a75d7-02f8-4b45-9147-b8251441ca75) | Yes | Status dot, time, actor | Compact truth | Codes first | Schedule | One line per event | Codes as titles |
| 37 | Railway | [Deployment drawer](https://mobbin.com/screens/fca24d24-ab3c-4dec-a5d3-e90b18e90af1) | Yes | State plus expandable detail | Progressive detail | Strong colour | Schedule | Hide diagnostics | Colour-only state |
| 38 | Cloudflare | [Version history](https://mobbin.com/screens/2dfb1cd3-26ac-4e63-9866-f293a0306177) | Yes | Paged history | Clear paging | Identical rows | Schedule | "1-25 of 40" | Unlabelled rows |
| 39 | Customer.io | [CSV import review](https://mobbin.com/screens/ea216cbe-fc77-4dd1-ae77-66bb8f2bce1b) | Yes | Steps, counts, blocked finish | Cannot commit errors | Errors separated | Import | Counts before commit | Errors only by export |
| 40 | Fresha | [Import preview](https://mobbin.com/screens/2d5e41af-fe36-493e-a2e3-0e1b0306d8a0) | Yes | Reason per row | Specific | Truncated columns | Import | Reason beside the row | Cut-off columns |
| 41 | Copy.ai | [Review and finalize](https://mobbin.com/screens/b140e578-daf5-4923-89a9-8d4530c4a432) | Yes | All / clean / issues | Focus on faults | Modal table | Import | Filter to problems | Table in a modal |
| 42 | Laravel Cloud | [Sign in](https://mobbin.com/screens/da4e69aa-9d8b-4f2e-9578-d9ad6d6c02b0) | Yes | Product as the picture | Relevant | Crops oddly | Login | Show the product idea | Stock photos |
| 43 | Klaviyo | [Sign in](https://mobbin.com/screens/fa29baf7-2cee-4a39-99f2-7dac72bf4086) | Yes | Password visibility | Fewer errors | Sales panel | Login | Show password | Sales copy |
| 44 | WorkOS | [Sign-in editor](https://mobbin.com/screens/1217327c-448c-43ee-afa0-06767b1853a2) | Yes | Split with image | Balanced | Generic photo | Login | Calm form column | Stock office image |
| 45 | Better Stack | [Look and feel](https://mobbin.com/screens/47f13a6b-5547-4aa6-bb4d-b8aa640e35d8) | Yes | Three theme thumbnails | Immediate | Small | Preferences | Visual theme choice | Text-only choice |
| 46 | Cal.com | [Appearance](https://mobbin.com/screens/bab021e9-2ca1-4fdc-b88f-7e4715ad639f) | Yes | Theme cards | Clear | Needs a Save | Preferences | Theme cards | Save for a local choice |
| 47 | Plain | [Appearance](https://mobbin.com/screens/6f315240-783e-460f-a698-2d79df004546) | Yes | Theme plus rows | Consistent | Weak thumbnails | Preferences | Radio semantics | Unclear selected state |
| 48 | Hashnode | [Members](https://mobbin.com/screens/46508d1c-b98f-4b0a-87c5-efe5ac68fb3f) | Yes | Members and pending | Separates states | Extra tab | Team | Pending is marked | Hiding invites |
| 49 | Vercel | [Members](https://mobbin.com/screens/ef2f4dd6-54a5-4a53-b954-2a59e9f9e8e2) | Yes | Role explained in menu | Informed choice | Long menu | Team | Explain each role | Role without meaning |
| 50 | Sentry | [Team members](https://mobbin.com/screens/6b778223-e7d5-42b1-82c9-ccd8d191ca0f) | Yes | Inline role and remove | Direct | Crowded settings | Team | Inline role change | Deep settings trees |
| 51 | Klaviyo | [Social accounts](https://mobbin.com/screens/32aa0033-4f4f-4394-9f35-abea3c3442db) | Yes | Account with state | Simple | Sparse | Connected accounts | State beside account | Card in card |
| 52 | Miro | [Integrations](https://mobbin.com/screens/e14e5aa5-1d3e-4641-aafd-30a037827d11) | Yes | Rows with one action | Consistent | No state words | Connected accounts | One clear action | Ambiguous state |
| 53 | Claude | [Disconnect dialog](https://mobbin.com/screens/abb68d0d-54bb-45ae-9363-ff29843a98ec) | Yes | Says what is kept | Reassuring | None seen | Confirmations | Consequence in one sentence | Vague warnings |
| 54 | Surfshark | [Disconnect device](https://mobbin.com/screens/258c97a4-8f9c-4300-95ee-2f329320ac79) | Yes | "Yes, disconnect" | Verb on the button | Danger looks normal | Confirmations | Name the action | Neutral danger button |
| 55 | Vanta | [Disconnect](https://mobbin.com/screens/35a83883-ca26-4326-9e31-e669e7eb7315) | Yes | Offers the safer route | Prevents loss | Long text | Confirmations | Red only for danger | Paragraphs in dialogs |
| 56 | Mailchimp | [Content studio](https://mobbin.com/screens/60f86a17-86da-423c-b44a-e114e74df74a) | Yes | Grid and list toggle | Choice of density | Loose spacing | Posts | Grid / list toggle | Letterboxed tiles |
| 57 | Square | [Image library](https://mobbin.com/screens/8caf5edb-616b-4a68-a254-0c1f2027516b) | Yes | Quiet image grid | Media leads | Little metadata | Posts | Media-first tiles | Missing state |
| 58 | Telescope | [Pick images](https://mobbin.com/screens/a34b0fb0-45f4-4e71-a6c3-d7ca79a2356c) | Yes | Order number on tile | Order is clear | Small | Composer media | Position badge | Order by colour only |
| 59 | Wix | [Blog posts](https://mobbin.com/screens/193593f7-5161-491c-a1fa-df6779aadc10) | Yes | Tabs by status | Familiar | Empty frame | Posts | Status tabs | Large empty frame |
| 60 | GoDaddy | [Blog posts](https://mobbin.com/screens/e786e31d-f2b0-4191-831f-9981c92fb4ae) | Yes | "No image" tile | Honest fallback | Boxed layout | Posts | Designed fallback | Grey boxes |
| 61 | Tally | [Empty state](https://mobbin.com/screens/0f2523c5-d61e-4384-a934-c169dbb1eaeb) | Yes | One sentence, one action | Clear | Ornament | Empty states | One next action | Large illustration |
| 62 | Mobbin | [Empty collection](https://mobbin.com/screens/f68b3864-e437-43b2-88b7-43a13f634513) | Yes | Explains the benefit | Short | None seen | Empty states | Say what will appear | Blank page |

## What the research says

1. **The picture is the post.** Planning tools that show media let people recognise a post without reading.
2. **Scope comes first.** Multi-account products put the switcher above the navigation, with the role.
3. **Gaps are information.** An empty day is worth showing when it leads straight to creating a post.
4. **Status needs words.** A dot plus a label survives colour blindness, greyscale and dark mode.
5. **Diagnostics open on demand.** Good activity lists give one plain line, then detail.
6. **Imports stop on errors.** Counts, reasons beside rows, and a finish button that cannot be pressed too early.

## Mapping to PublishFlow

| Screen | References used | Result |
|---|---|---|
| Shell | 26, 31, 34, 35 | Client switcher on top, grouped navigation, inset work sheet |
| Login | 12, 42, 43, 44 | Split layout, product idea as artwork, password visibility |
| Dashboard | 8, 9, 28 | Seven-day media strip, attention queue, month counts as links |
| Calendar | 1, 2, 5, 11, 17 | Month, week and agenda; larger media; create on a date |
| Composer | 6, 7, 21, 22, 58 | Editor, preview and schedule side by side; save bar stays visible |
| Posts | 56, 57, 59, 60 | Grid or list, status tabs, designed caption-only tile |
| Schedule | 11, 27, 36, 37, 38 | Grouped by day; diagnostics expand |
| Import | 39, 40, 41 | Clear steps, problems filter, blocked commit |
| Settings | 25, 45-55 | Setting rows, theme cards, plain confirmations |
