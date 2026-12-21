# Progress

Branch `feature/premium-ui-redesign`, started from `dd683456` on `main`. Nothing was pushed, merged or deployed.

| Phase | State | Commit | Notes |
|---|---|---|---|
| 0 Audit | Done | | [audit.md](audit.md); baseline type check and 37 tests passed |
| 1 Mobbin research | Done | | [mobbin-research.md](mobbin-research.md); 62 screens inspected |
| 2 Direction | Done | | Direction C, "Premium Agency Workspace", variation C1 (inset sheet), chosen by the product owner |
| 3 Design system and themes | Done | `4d96b2c` | [design-system.md](design-system.md) |
| 4 Shell | Done | `4d96b2c`, `37092dd` | One navigation at a time since `37092dd` |
| 5 Sign-in and invite | Done | `8b6111e` | |
| 6 Overview | Done | `3ac12b3` | |
| 7 Calendar | Done | `3ac12b3`, `955c32a` | Second visual pass in `955c32a` |
| 8 Composer | Done | `3ac12b3`, `955c32a` | |
| 9 Posts and media | Done | `3ac12b3` | |
| 10 Schedule | Done | `3ac12b3`, `844bac0` | |
| 11 Bulk import | Done | `8b6111e`, `37092dd` | |
| 12 Accounts, team, preferences | Done | `8b6111e` | |
| 13 Error and empty pages | Done | `8b6111e`, `844bac0` | `global-error` not exercised |
| 14 Responsive and accessibility | Done | `844bac0`, `955c32a` | 9 widths, 72 axe scans, 0 findings |
| 15 Backend integration | Done | | No backend change; all browser suites except publish-ui pass |
| 16 Browser testing and refinement | Done | `37092dd` to `955c32a` | Two visual passes in light and dark |
| 17 Report | Done | | [final-report.md](final-report.md) |

## Decisions

- Square media frames instead of 4:5, because 4:5 cut the words off designed posts.
- Pages share one left edge instead of being centred.
- Preferences are per browser, not per account: the API has no place for them, and none was added.
- No media library: the API cannot list a client's assets.
- On phones, Sign out is in the navigation drawer.

## Known issues

See "Remaining work" in [final-report.md](final-report.md).

## Next action

Review the branch, then decide on merging. See the deployment checklist in the final report.
