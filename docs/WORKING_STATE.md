# Current working state

Updated: 2026-11-28. For older decisions, see the [history through November 25](WORKING_STATE_HISTORY_2026-11-25.md)
and the [November 26 handoff](https://github.com/ldobranov/3mm/blob/8d3ecdb1d2dfad430892bc45680fd3b80b02758f/docs/WORKING_STATE.md).

## Active task and next result

| Baseline | What is verified |
| --- | --- |
| Published pilot | [v0.3.20](https://github.com/ldobranov/3mm/releases/tag/v0.3.20), `4fb5a44`: the 24-file pilot change (`ffe5c7e`) plus the version bump. It does **not** include the later fixes below. |
| Core source | `main` at `630e136`: [CI #254](https://github.com/ldobranov/3mm/actions/runs/46165754236) passed on its first attempt. That commit changes one test, not Core at runtime. |
| Owner's Raspberry Pi | On Nov 28 the owner reported a clean Standalone 0.3.19 install on a new SD card and successful I²C enablement. No device check or deployment was performed for this handoff. |

The next decision is which of the post-0.3.20 changes to include in a release
candidate. Green source CI is not an installed upgrade or rollback check.
Independent component updates also need their own delivery: updating Core alone
does not replace a pinned connector worker.

## Changes on main after v0.3.20

| Capability | Change and evidence |
| --- | --- |
| CAP03 · component workers | `6cd913f` persists the queued request, then releases the workflow lock before starting the worker. A lost scheduling reply is still not permission to retry. [CI #251](https://github.com/ldobranov/3mm/actions/runs/46151061934) |
| CAP04 · update outcomes | `81935e4` lets the original administrator look up a prior terminal result by request ID and target. A stale or absent receipt does not authorize a second submission. The waiter test follow-up is described below. |
| CAP05 · application storage | `001c25a` serializes competing migrations and refuses an unknown history without changing the database. [CI #247](https://github.com/ldobranov/3mm/actions/runs/46121217593) exposed a stale test double; `51d3476` verifies closure of actual SQLite connections. [CI #248](https://github.com/ldobranov/3mm/actions/runs/46124723810) |
| CAP06 · connector settings | `c2cb9d1` distinguishes a confirmed save from a failed refresh; the panel offers a read, not a second write. [CI #241](https://github.com/ldobranov/3mm/actions/runs/46057534886) |
| CAP07 · delivery and retries | `96dcfad`, `dfddc83`, `038b81b`: waking already-due work avoids a write, counters share one snapshot, and delayed heads do not crowd ready subscriptions out of the batch. `cc5c7e7` compares retry deadlines by instant across UTC offsets without rewriting existing rows. FIFO and grants are unchanged. [CI #250](https://github.com/ldobranov/3mm/actions/runs/46135649230) |
| CAP08 · lost task replies | `355babb` records which phase the original request reached in the regression test. An unknown result, even with zero recorded progress, does not prove the application had no effect. Look up the original task; do not replay it. [CI #249](https://github.com/ldobranov/3mm/actions/runs/46132002233) |
| CAP12 · HTTP connectors | `1ec3b26` retains the observed HTTP status of a truncated response without publishing a partial body or replaying the request. A 201 alone does not prove its response completed. [CI #246](https://github.com/ldobranov/3mm/actions/runs/46116152010) |
| CAP19 · diagnostics | `fb60fe2` shares an in-flight observation within a tab. The full offline report distinguishes the selected build from the build that replied, without assigning the mismatch to an individual failure. [CI #242](https://github.com/ldobranov/3mm/actions/runs/46059575630) |

**Why the lifecycle test changed.** [CI #252](https://github.com/ldobranov/3mm/actions/runs/46156093755)
missed the guard update within two seconds. The test-only trace in `0d08e17`
showed that [CI #253](https://github.com/ldobranov/3mm/actions/runs/46158250872)
had not observed the first SQL read. In a local replay of the same test order,
the request already had a database connection: Python spent 3.43 s collecting
prior objects while preparing that first read. This was measured locally, not
on the GitHub runner. With `630e136`, one collection took 3.10 s **before**
the test acquired the lock; the waiter attempted the guard update 83 ms after
collection ended and returned HTTP 409 without invoking the helper. The
two-second wait, automatic GC and its thresholds were unchanged. The ordered
local run through test 1,556 had 1,552 passes and four skips. The subsequent
full CI passed frontend, tooling and both Linux groups (7,866 passed / 617
skipped; 1,290 passed / 11 skipped).

## Pilot evidence and remaining friction

- **Clean install / C5.** On clean Debian 13 x86-64 the [public 0.3.19 walkthrough](INSTALLATION_GUIDE.md#standalone-pilot-core-0319-to-a-monitor-quote) reached a live Monitor quote. The verified Monitor 0.8.4 ZIP is supplied separately. With the exact 24-file candidate later included in 0.3.20, one Setup submission led to a successful first login; Devices → Extensions → Open worked without seeding the menu. Monitor displayed a fresh Coinbase BTC/USD quote (61,486.18) after approving only `connector:coinbase` and `monitor_configure`. Confirming a connector address did not grant access. This was a local x86-64 install, not a run of the published 0.3.20 binary on ARM.
- **Offline admin / CAP09.** The pilot bundles startup icons locally; signing in no longer requires an external stylesheet. The first-login handoff waits for the login page and Core, not the optional Runtime. External application data feeds still need network access.
- **Update and rollback.** On a separate 0.3.18 → 0.3.19 update, the open Monitor tab received a new quote with unchanged package, settings and rights. A controlled startup failure rolled a second copy back to 0.3.18. The saved settings survived, but access needed explicit review-key recovery and reapproval. The older dialog offered both connectors: CoinGecko was unchecked before granting only Coinbase and `monitor_configure`. Monitor then received a new quote with the original settings. Recovery of a review key is not itself a grant.
- **Older browser tabs.** A page already cached by 0.3.17 can survive the first update without requesting fresh HTML. Use the [old-panel recovery instructions](INSTALLATION_GUIDE.md#if-a-browser-tab-still-shows-the-old-panel). Neither this case nor the x86-64 rehearsals are proof of an on-device upgrade to the current source.

## Scope decisions to carry forward

- CAP16 is accepted for reviewed v2 status reports; CAP19 for Standalone/Full
  recovery on the trusted LAN; CAP20 for the supported resource profiles.
  CAP21 is closed for the supported authoring profile, not every future app.
  See the [CAP plan](CORE_SIMPLIFICATION_PLAN.md) for boundaries and the
  [authoring guide](APPLICATION_DEVELOPMENT.md) for the supported workflow.
- CAP03/04 upload-contention work is a checked slice, not full CAP closure.
  CAP15 Terminal/Cockpit is parked. Keep the local Devices link, optional
  console, independent modules, and other tools out of the pilot release set
  unless separately selected. Preserve their source, tests and rollback data.
- Product direction: a separate extension marketplace (server and client)
  with sales and 3mm commission. It is distinct from the e-commerce 3mm Store;
  pricing, payments, licensing, review and delivery are not in pilot scope.
