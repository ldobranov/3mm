# Current working state

Updated: 2026-12-29. For older decisions, see the [history through November 25](WORKING_STATE_HISTORY_2026-11-25.md)
and the [November 26 handoff](https://github.com/ldobranov/3mm/blob/8d3ecdb1d2dfad430892bc45680fd3b80b02758f/docs/WORKING_STATE.md).

## Active task and next result

**Core 0.3.24 candidate — platform support for managed services and routes.**
The [G5 integration](CORE_SIMPLIFICATION_PLAN.md#план-за-завършване-на-gateway)
is closed on base 42143c5. The Gateway application is a separate delivery.
Exclude the independent localization, terminal and Cockpit work. The clean
Core group passed on Linux (8,220 passed, 619 conditional skips); frontend
1,070 passed, type checks and build passed. Full device acceptance used a
separate card. Require green main push CI for the exact version commit before
tagging v0.3.24. No device deployment.

## Earlier work

**Local [0.3.23 candidate](RELEASE_NOTES_0.3.23.md), not published.** CAP10/11
(`343e604`) and [CAP12 email](EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap12--smtp-notifications)
(`8cdbd6b`) exclude CAP15/Cockpit. The application project must declare the
optional connector, reuse a durable message ID, and retire its external mailer
before enabling the new path. No product, Pi, real mailbox or grant was changed.
Next: check the adapted application with a matching connector worker on an
isolated installation. Push, CI, tagging and publication remain separate gates.

Local evidence: CAP10/11 (44 Python, 39 UI passed), connector/permissions and
release checks (559 passed; 15 worker startups blocked by a missing shared
library in isolated Python 3.13). The worker/component rerun on Python 3.12
passed 51, including those 15. Tests requiring distinct system users were
skipped without root. Final package-validation and authoring checks passed 96;
both packaged TLS modes passed against loopback only. UI: 65 passed plus a
connector parser rerun (6 passed including one new case), type-check and build;
Firefox checked the Bulgarian dialog with simulated settings at 1280 and 390 px.

## Previous verified work

**CAP10 pilot — one public form and a private staff screen.**
One reviewed package can serve both from the same application-owned database.
Only the separate, explicitly enabled form is public; staff access remains
authenticated. On an isolated, loopback-only Debian 13.7 copy of 0.3.22 with
the candidate overlaid, a neutral packaged service and its compiled operator
route passed the guest/staff race (one durable claim), discarded-response
replay (same private number, no duplicate), and public shutdown (guest GET/POST
refused, authorized non-admin staff can still inspect, cancel and reclaim).
These were HTTP/operation checks, not a browser run of either product. See the
[declaration and consent contract](PUBLIC_WEB_EXTENSION_PLAN.md#cap10--one-public-form-and-a-private-staff-screen).

**Product handoff and acceptance:** The Reservations project received the checked
CAP10 overlay (`6114b18c67e7`). Real Firefox on a separate Debian 13.7 installation
found that Reservations 1.1.0 sent a charset suffix and got HTTP 415. The app
project corrected the form submission and the staff refresh in 1.1.1 (ZIP
SHA-256 `9467b6cf9f9ab710bee45cdda008ff248866ea6e59a775eb4e11a6123502cc09`).
The guest route refused access before explicit lab consent. In two independent
browser races, each pair of guests requested the same sector/day; each time
only one booking was made (200/429) and only the winner saw its number.
With no manual reload, confirmation to occupied took 3.86/0.88 s on the
view-only reception display and 0.47/3.64 s on the ordinary staff map. After
staff cancellation the display showed free in 1.53/1.47 s. These are local
measurements, not a network-wide latency guarantee.

**Device handoff:** The earlier CAP10 deploy staged only the 1.1.1 package.
The owner subsequently confirmed booking, cancellation and a map by URL on
1.1.1. At the next preflight Reservations **1.1.2** was already active.

**CAP11 — private staff files in a mixed public-form application.** Core now
accepts explicitly declared file-contract-v2 staff routes alongside one guest
form. Fresh file scopes are unchecked. An isolated Debian 13.7 lab confirmed
independent opt-in, staff upload and checksum-bound replacement, view-only
read, denial to guests and the native service caller, and removal of file
access without disabling the form. See the [authoring contract](APPLICATION_FILES.md).
Only four Core sources changed in the local device build
`local-cap11-ee9854b6f58520ac328f`; previous is `local-cap10-2546e522374059ee0948`.
After the standard deployment Core, Agent, admin web, site and the existing
1.1.2 app were available. Catalog, grants, application configuration, public
listener and five application-table fingerprints matched the preflight.
No product package was installed, no access approved and no release published.
The current app host has no optional Pillow provider. The app project owns the
1.1.3 map upload, in-place editing and dependency-aware deletion. The exact
1.1.3 ZIP (`3e06bd8185aa0c59d5dfa35c9596d375f63a86b5bee60d89e2beff4915556222`)
passed Core package admission and real staff-UI compilation on the isolated
Debian, without requesting an image-transform provider. The owner will upload
and test the product on Raspberry; no live deletion or booking was attempted.

**Published [v0.3.22](https://github.com/ldobranov/3mm/releases/tag/v0.3.22):**
CAP06 and C1a/C1b passed [CI #258](https://github.com/ldobranov/3mm/actions/runs/46367928151);
release commit `7a72aa4` passed [CI #259](https://github.com/ldobranov/3mm/actions/runs/46475908244)
and [Release #84](https://github.com/ldobranov/3mm/actions/runs/46482732860). The public
stable release has five archives, three matching manifests and SHA256SUMS; CAP15/Cockpit is excluded.

**CAP06 — connection setup and reviewed startup.**
From the Extensions card an administrator can configure a connector before the first
start, review its destination and declared access, and explicitly approve and start
the package. Editing a running connection withdraws its old approval; saving or
closing the review does not restart the process. Only a confirmed approval for the
same package can trigger the guided start or restart. A lost response is not retried.
On a private, loopback-only Debian installation with Child Center 0.7.23, declining
left the first installation disabled. Changing the active connection and declining
kept the same process without effective access. Approval restarted it with effective
access; a stale approval returned 409 without another restart. No live upstream was used.

**C1b — explicitly add a reviewed proposal to Extensions.**
C1a is separately committed at `329ccd2`. C1b uses the same producer contract
and an expiring review receipt bound to the authenticated admin/session, source,
offer and exact archive. Registration rechecks recipient access and integrity
and uses the shared catalog writer without compiling, installing or granting.
If the administrator later chooses installation in Extensions, the UI build is
a separate step. Standalone compiled UI without an inactive lifecycle remains
review-only. See the [C1b contract](EXTENSION_PLATFORM_V2_PACKAGE_INSPECTION.md#c1b-изрично-добавяне-на-прегледания-пакет).

**Store → guided startup (on CAP06 `0413d94`, local).** The original Store card
added the exact Child Center 0.7.23 ZIP, but permission preview then returned
409 `unsupported_authority`: the connector was saved, while the registered
package had no built interface. Core now reports that missing prerequisite.
Only “Prepare interface and review access” builds it; neither saving, adding,
nor opening the dialog does so. After an unconfirmed preparation the dialog
offers a status refresh, without repeating the build, granting or starting.
On isolated Debian with Store Server 0.1.2 and Client 0.1.4, the saved setup
reached a real review, then an explicitly approved first start with effective
access. A new empty receiver also reached review without a file picker or
advance activation. The optional connector was unchecked; closing the review
left Child Center disabled with no effective grant. Reopening it and explicitly
approving started the app with effective access, without a second build.
No external Barsy service or Pi
was contacted. Checks: 88 Linux backend tests, 394 frontend tests, type check
and production build. The C1a host-contract test also passed independently on
`0413d94` (5 tests); keep it separate from C1b and the parked CAP15 work.

Verified with the original Store Server 0.1.2 on A and Store Client 0.1.4
on B, two isolated Debian 13 installations. From the real Child Center 0.7.23
card the administrator inspected, added and opened Extensions: exactly one
staged card with the separate “Install and activate” action. Repeating the same
confirmation returned 200 without a duplicate. B gained only the one catalog
row and original 95,314-byte ZIP; A, both sets of installations/grants and all
compiled assets were unchanged. Before the successful run, changing one byte
in transit after inspection returned 409, and withdrawing the recipient after
inspection returned 403; both left the catalog, archives, installs and grants
unchanged. No changes to either Store project, Child Center or rasp-3mm.
Checks: frontend 129 passed plus type check and production build; backend 97
passed on Windows, and 44 passed in an overlapping Linux group which included
the four POSIX-only link tests. The checks above did not deploy to a device.

**rasp-3mm — C1a/C1b-only test deployment (no new public release):** the
standard immutable Core installer activated `local-9503bb956e22c1b49ab098fc`,
with `v0.3.21` as its rollback target. The all-component deployment helper
would have replaced the independently installed default application host; it
was not used. Both proposal routes and the served frontend asset were verified.
Core, Agent and web returned 200; all ten independent component pointer pairs,
the catalog, app configurations, installation and grant tables matched their
pre-deploy state. No reboot or changes to the three installed apps. Local
checks on the isolated candidate: 1,027 frontend tests, type check and build,
101 Linux backend tests. No CAP15/Cockpit or independent application changes.

**rasp-3mm — real Store card, 2026-11-30: owner confirmed transfer and installation.**
The owner updated Store Server to 0.1.2 and Client to 0.1.4. Core source
`free` now uses certificate-verified loopback HTTPS. Only the exact offer
for Child Center 0.7.23 is exposed there; its sole recipient is `rasp-3mm`.
Unauthenticated access was denied; the authorized metadata matched the
published identity. From the real card, inspection verified the 95,314-byte
ZIP, but “Add to Extensions” returned HTTP 409 after 4.5 s. A fresh review
also returned 409 during inspection. On the producer side the refusal was
classified as `application.host_handler / host_file_error`. The available
evidence does not distinguish an authority refusal, executor issue or timeout.
At the end of that first attempt: no catalog addition, no installation or grant
changes; Core, Agent, web and previously running apps remained healthy.
The owner subsequently added and installed the package from the real card;
a later read-only device check confirmed the exact 0.7.23 artifact active.
The owner confirmed the seven earlier HTTP 422s on Barsy setup were resolved
by saving the plain service origin without a path. A subsequent read-only
Pi check found the HTTPS binding enabled, its credential reference current,
and Child Center active but in `review_required` after the save. Three
`barsy_check` and five `barsy_articles` UI operation calls returned HTTP
200 from Core; there were no `barsy_api` connector attempts or upstream HTTP
statuses. The owner subsequently confirmed that stopping Child Center,
reviewing access with the Barsy connector selected and starting it again
worked, and accepted the pilot. No additional device test was run for this
acceptance. That manual stop/review/start sequence motivated the local CAP06
flow above; the pilot device was not changed.

**C1a — an exact package proposal, independent of its producer (local; no release or deploy).**
A Core administrator can inspect a package offered by any configured producer.
Opening the link fetches no ZIP. On explicit inspection Core checks recipient,
current offer, size, SHA-256 and manifest, and uses the same read-only review as
manual ZIP inspection. No source catalog, package staging or permission grant.
This supersedes the catalog/file-based C1a and its earlier Store handoff bundle.
See the [producer and application-host contract](EXTENSION_PLATFORM_V2_PACKAGE_INSPECTION.md#c1a-общо-предложение-за-преглед-на-пакет).

Two disposable Debian 13 v0.3.21 installations with the candidate, separate
databases, identities and credentials, shared only an isolated loopback network.
Source A used the actual Store service to draft and publish the original Child
Center 0.7.23 (95,314 bytes, SHA-256 `3e879053bbc1e805e31e16c4712017313ed04f4a20bb69d27914e4ca5c5dfb23`);
0.7.22 remained a real unpublished draft. The test generator created a private
4,273-byte manifest-v2 ZIP with no Store record. Both producers delivered via
Core's actual recipient-bound bridge, authenticated local RPC and response
relay; the application-side operation handlers and two cards were test adapters,
not new Store binaries. In Firefox on B both proposals reached the same review:
new package, permissions not evaluated. No file picker or installation request.
Repeat succeeded. Thirteen live refusals included wrong recipient/source,
draft, withdrawn offers, stale identity, changed bytes, foreign session and
a truncated HTTPS transfer. Grants, catalog, installations, stored ZIPs and
compiled assets on both sides matched before/after. No child processes started
during review. No changes to sibling applications or Raspberry.
Verification: 102 Linux backend tests passed (package inspection, proposals,
invocation and access), 63 frontend tests passed; production build and type
check passed. The disposable Linux overlays and their test keys were removed.

**Independent Store integration (local):** the Store team confirmed the new
22,519-byte Core handoff (SHA-256 `593662f2897e01216de05f1c97e8ff638b6faa3a5a0a2a9ef3349b57abe42e7f`).
We validated its two returned ZIPs and installed them through Extensions on
separate, fully booted Debian 13 copies with the C1a candidate:
Store Server 0.1.2 on A (`d04d78d7204236b93a3666a1a7b10a3d725cb80ad42267f2682396fe368e5870`),
Store Client 0.1.4 on B (`e4a0f0935e6d5d9cb37dea805e0ca533d85bbfdb9c70934c613471515c42f007`).
The pair had separate Core databases, identities, a private link without a
default route, and verified HTTPS. There were no substitute cards, service
handlers or file executors. On A, the Store uploaded both original Child Center
ZIPs through its normal file service. Only 0.7.23 was published and offered to B.
In Firefox on B, the real Store card opened the local Core review without a ZIP
picker. Explicit inspection returned HTTP 200 for the original 95,314 bytes and
digest above, catalog status `new`, permissions `not_evaluated`. Draft 0.7.22
was absent from the catalog. Direct checks refused an unauthenticated receiver
(401), unauthenticated source request (403), draft (403), and mismatched
version (409). With B's real review screen already open, withdrawing the
recipient on A blocked the next explicit inspection (403). Before/after hashes
matched for both Core catalogs, installation and grant tables, stored package
ZIPs and compiled assets. Installation beyond review, release and device
deployment are outside C1a.

| Baseline | What is verified |
| --- | --- |
| Published pilot | [v0.3.21](https://github.com/ldobranov/3mm/releases/tag/v0.3.21) includes the post-0.3.20 changes below. |
| Core source | `3951508` changes only VERSION on `81e334e`; [CI #256](https://github.com/ldobranov/3mm/actions/runs/46174221191) and [Release #83](https://github.com/ldobranov/3mm/actions/runs/46177491418) passed. |
| Standalone first user / C5 | On fresh Debian 13 x86-64 the [stable walkthrough](INSTALLATION_GUIDE.md#standalone-pilot-latest-stable-core-to-a-monitor-quote) selected public v0.3.21 at run time. One Setup submission, first login and Devices → Extensions → Open led to a fresh Coinbase BTC/USD quote. No menu was seeded. |
| Owner's Raspberry Pi | Owner reported a successful direct 0.3.19 → 0.3.21 update with Monitor continuing without errors. Read-only inspection confirmed current 0.3.21, previous 0.3.19 and HTTP 200 readiness for Core and Agent. No rollback or restart was performed on the Pi. |

On a separate Ubuntu 24.04 x86-64 copy running the public 0.3.19, Firefox showed
a fresh Coinbase BTC/USD quote before the test. A deliberate web startup failure
in the public 0.3.21 update triggered automatic rollback. Core and Agent recovered
on 0.3.19; Monitor's package, settings revision/content, recorded Coinbase scope
and `monitor_configure` right matched the baseline. Its previous approval was
no longer effective: the old tab retained the price but received no new quote;
after reload the display was gone. A fresh admin login confirmed HTTP 409
(`review_key_recovery_required`).

On the owner's approval, the admin panel recovered the review key on that
same copy. Recovery alone left access ineffective. The review preselected
only Coinbase and `monitor_configure`; CoinGecko was unchecked. One approval
made exactly that selection effective. About 26 s later, Firefox displayed a
fresh Coinbase BTC/USD quote of 59,280.26 (previous display: 59,310.40).
The settings content and revision matched in both the UI and stored data;
the Monitor package and instance also matched the pre-update baseline.
The copy was stopped with its state preserved. No Raspberry Pi was contacted
during reapproval; this proves recovery on x86-64, not a Pi rollback.

Independent component updates also need their own delivery: updating Core alone
does not replace a pinned connector worker.

The clean Debian run used the tagged installer, its matching public package
and the organizer's hash-verified Monitor 0.8.4 ZIP. After a single approval,
Firefox displayed 59,254.80 USD per BTC (Coinbase sample received about 50 s
after approval, not stale). A read-only check found only `connector:coinbase`
and `monitor_configure` granted, with Core and Agent both ready. Configuring
the required CoinGecko address did not grant its use. The copy was stopped;
this run used neither the Pi nor hardware interfaces. Future installs select
the latest stable tag once; repeat this walkthrough for a new release before
calling that version verified.

**0.3.22 technical rehearsal (not independent acceptance):** the public guide
selected v0.3.22 on fresh Debian 13 x86-64. One Setup submission and login led
from Devices to Extensions with no seeded menu. The separate Monitor 0.8.4 ZIP
produced a new Coinbase BTC/USD quote of 58,222.66 about 52 s after one approval.
Read-only inspection confirmed only `connector:coinbase` and `monitor_configure`;
Core and Agent returned 200. The disposable guest was stopped. No Pi was contacted.

**Next: one independent pilot participant (not yet accepted).** Start with the
[Standalone walkthrough](INSTALLATION_GUIDE.md#standalone-pilot-latest-stable-core-to-a-monitor-quote)
linked from the stable release. It selects the latest stable tag once; the
organizer supplies the original Monitor 0.8.4 ZIP separately. On clean Debian
13, the participant should follow the guide without coaching, approve only
Coinbase and `monitor_configure`, and return the selected tag, fresh BTC/USD
quote and observation time, or the first step that needed help. The earlier
0.3.21 rehearsal and the Store integration tests are not independent acceptance.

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

- **Earlier clean install / C5.** On clean Debian 13 x86-64 the [public 0.3.19 walkthrough](https://github.com/ldobranov/3mm/blob/v0.3.20/docs/INSTALLATION_GUIDE.md#standalone-pilot-core-0319-to-a-monitor-quote) reached a live Monitor quote. The verified Monitor 0.8.4 ZIP is supplied separately. With the exact 24-file candidate later included in 0.3.20, one Setup submission led to a successful first login; Devices → Extensions → Open worked without seeding the menu. Monitor displayed a fresh Coinbase BTC/USD quote (61,486.18) after approving only `connector:coinbase` and `monitor_configure`. Confirming a connector address did not grant access. This was a local x86-64 install, not a run of the published 0.3.20 binary on ARM.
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
