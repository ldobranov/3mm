# 3mm

[![Latest stable release](https://img.shields.io/github/v/release/ldobranov/3mm?label=stable)](https://github.com/ldobranov/3mm/releases/latest)
[![CI](https://github.com/ldobranov/3mm/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ldobranov/3mm/actions/workflows/ci.yml)

3mm is a modular edge-control platform for Raspberry Pi and Linux devices. It
combines a central Core, a persistent device Agent, provisioning and reviewed
applications through common capability contracts and SDKs. Builder, dashboards
and other product features live in optional source packages/libraries.

**Install:** [Latest stable Core release](https://github.com/ldobranov/3mm/releases/latest).
The Standalone pilot uses one device on a trusted LAN and a separately supplied
Monitor 0.8.4 ZIP. The installer does not install Monitor or grant it access.

**Verified with [v0.3.21](https://github.com/ldobranov/3mm/releases/tag/v0.3.21):**
a clean Debian 13 x86-64 install reached a fresh Coinbase BTC/USD quote through
Setup, first login and **Devices → Extensions**, using only Coinbase and
`monitor_configure`. The owner also updated a Raspberry Pi directly from 0.3.19
with Monitor still working. On a separate x86-64 copy, rollback to 0.3.19
preserved settings; Monitor resumed after [explicit reapproval](docs/INSTALLATION_GUIDE.md#if-monitor-loses-access-after-a-core-rollback).
These are results for the tested versions, not a guarantee about the next release.
The physical clean-install evidence below is for [0.3.12](docs/RELEASE_NOTES_0.3.12.md):
Standalone on a 64-bit Raspberry Pi (`aarch64`) on a trusted LAN. Clean
installation passed; the owner confirmed restart and access checks, restore on
separate media, and the 0.3.11 → 0.3.12 upgrade and rollback. This is a pre-1.0
release, not a claim of Internet-facing readiness. Automatic pairing, remote
Agents and Zero W were outside this acceptance. Native application approval
allows Linux code to run; it is **not a sandbox**.

## Start here: one Raspberry Pi

1. **Install:** Follow the [Standalone pilot walkthrough](docs/INSTALLATION_GUIDE.md#standalone-pilot-latest-stable-core-to-a-monitor-quote).
   Use a Debian 13–based system for the pilot: the Full profile requires Node.js 20 or newer.
   The default keeps your existing Ethernet or Wi-Fi connection; it does not
   start a setup access point.
2. **Set up:** On the same trusted LAN open `http://<device-IP>:8895/setup`,
   select **Standalone** and **Keep the operating system's connection**, and
   enter your administrator username, email and password. After Setup finishes,
   open `http://<device-IP>/user/login` and sign in with that email and password.
3. **Open your first application:** On **Devices**, choose **Extensions**.
   A fresh installation intentionally has no sidebar menu. Get the separate Crypto Monitor 0.8.4 ZIP
   from the pilot organizer. It is not included in the Core release. Follow the
   [package check and approval steps](docs/INSTALLATION_GUIDE.md#install-monitor-and-check-the-first-quote)
   to display BTC/USD in the browser with only Coinbase and your `monitor_configure` permission.
4. **Protect your data:** In **Settings → Backup and recovery**, create a backup
   and download a password-protected recovery file. Keep it off the Pi: a local
   backup on the SD card cannot recover a lost card. See [restore from file](docs/BACKUP_AND_RESTORE.md#administrator-workflow).

**Already on 0.3.11?** Use the [one-time console upgrade](docs/INSTALLATION_GUIDE.md#one-time-upgrade-to-the-neutral-source-layout),
not the old web updater. Factory reset is neither an upgrade nor a restore.
Starting with 0.3.16, reset returns to Setup without creating a development
administrator; see the [reset precautions for 0.3.12–0.3.13](docs/DEVICE_ADMINISTRATION.md).

## What works

- **Core and web application** — authentication, roles, settings, dynamic
  navigation and device management.
- **Persistent Agent** — stable device identity, health and inventory,
  pairing, heartbeat, command processing, reconciliation and offline outbox.
- **Shared Device/Node Platform** — versioned neutral inventory and one capability
  registry for module, native and firmware providers, with advertised runtime
  features, strict optional capability contracts, authority/lifecycle and an
  independent mock client. Discovery does not grant execution authority; fresh
  health is distinct from persistent selection. Fleet is optional, not a prerequisite.
- **Hardware capabilities** — deterministic mock profiles and opt-in native
  Raspberry digital input/output through the official `gpiod` bindings,
  edge-driven inputs and safe bounded output pulses.
- **Provisioning and recovery** — browser-based first setup, Wi-Fi scan and
  rollback, an open setup-only access point, secret-free recovery prefill,
  administrator-controlled network recovery and Standalone/Hub/Node roles.
- **Device administration** — audience-aware dynamic menus, audited Raspberry
  restart and an explicit 3mm factory reset that returns an installed device
  to first-boot setup.
- **Backup and diagnostics** — encrypted local snapshots, transactional
  restore with rollback, password-protected disaster-recovery downloads and
  secret-redacted diagnostic bundles. Administrator-only alert summaries and
  explicit bounded audit retention are available; no notifications or automatic
  purge are scheduled. Backup-key rotation is root-local, dry-run-first and shares
  the backup/restore/update mutation lock; existing archives are never re-encrypted.
- **Extensions** — Manifest v2 application services, reviewed compiled Vue
  routes and reusable components, with scoped SDK operations and application-owned
  transactional data. The former declarative CRUD product is preserved separately,
  not loaded as an in-Core application runtime.
- **Extension resource access (test Beta)** — inspect declared package requests
  without installation, then review and explicitly approve/apply exact installed
  resources for supported reviewed-native headless applications or the separate
  exact-build reviewed UI profile. Revocation and
  lifecycle/recovery changes fence new effects without replaying uncertain work.
  Application event publication has content-bound durable receipts; declarations
  alone grant nothing. User roles and application resource rights remain separate.
- **Public application UI host (test Beta)** — `@platform/application-ui/v1` exposes
  fresh `getInfo()`, module-bound `invoke()` and additive optional `sessions`.
  Source/build/entrypoint and
  audience stay bound; the host exposes no token, private store or general HTTP
  client and never automatically retries an uncertain command. Exact native/UI
  approval pins the entire compiled build; this is not browser isolation. See the
  [public contract and local review flow](docs/EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md).
- **Separate WP4 test package** — a neutral, headless Manifest v2 / SDK 1.3 fixture
  for admin echo, bounded private-file access and content-bound receipts. Build and
  upload [WP4 Test](modules/wp4-test/README.md) separately through Extensions;
  the ZIP is not bundled or installed by Core updates and ships no trust/grants.
- **Separate neutral UI/SDK reference** — build/upload the opt-in scoped
  [Application Reference](modules/application-reference/README.md) against an
  explicitly reviewed mock capability contract. Operator/kiosk UI uses only the
  public host, preserves uncertain request IDs and separates human access from
  service resource grants. Windows/Linux scoped ZIPs normalize source newlines
  and ZIP metadata; the default compatibility profile remains unchanged.
- **Opt-in local interactive sessions (test Beta)** — one M21 SDK/browser contract,
  exact M20 resource review and independent live human permission, bounded
  WebSockets, and a reviewed self-provider in a separate systemd dynamic-user
  cgroup. The temporary workspace has no Core secrets, host-home/Windows-mount or
  network access. Revocation and disconnect stop owned workers; uncertain input
  is not replayed. The full installer ships but does not enable the optional units.
  Old unrestricted prototypes remain off. Node execution and a local relay use
  separately configured components; complete remote Terminal UI and public Cloud
  are not claimed.
  See the [trial procedure](docs/M21_LOCAL_TERMINAL_TEST.md) and
  [M21 release boundary](docs/M21_CORE_INTERACTIVE_SESSIONS_PLAN.md).
- **Separate relational WP4 test package** — build/upload
  [WP4 Relational Test](modules/wp4-relational-test/README.md) for bounded own-SQLite
  migrations, explicit grants, replay/conflict and revocation checks. Catalog upload,
  local native review, preparation and start remain separate actions; no Core update
  automatically trusts, grants or activates it. Application records are not Core
  transaction receipts; reviewed-native execution is not a sandbox.
- **Private storage (test Beta)** — exact private-file read/write review, signed
  SDK execution, bounded paths/bytes and durable receipts. Relational declarations,
  transaction grants, atomic SQLite receipts and protected preparation/recovery
  support a verified prepared database through the existing SDK transport.
  Normal restart does not run migrations; uncertain completion is not replayed.
  General database lifecycle and public activation remain gated, not auto-enabled.
- **Explicit relational upgrade/recovery (test Beta)** — exact-source stopped
  catalog-version adoption, forward-only owned-database migration and separate
  published-result/rollback/partial-restore reconciliation through the existing
  privileged helper and non-root Core worker. Fresh native review and resource
  grants remain separate; no automatic retry, activation or evidence deletion.
  See the [local administrator flow](docs/EXTENSION_PLATFORM_V2_RELATIONAL_UPGRADE.md).
- **Installable themes** — compatible v1 palettes and v2 design packages with
  Core-owned layout/component variants and bounded local fonts/logos, without
  arbitrary CSS or executable code. Upload, enable, disable and delete versions in
  Extensions; select an enabled version or built-in appearance in Settings.
  Invalid or disabled packages fall back safely; temporary network failures retain
  the last verified theme. Existing custom settings remain.
- **Shared extension UI** — `@platform/ui/v1` exposes the same native Surface,
  Button and Dialog primitives used by Core. Reviewed compiled UI can inherit
  the current theme without private Core imports, copied styles or a second Vue
  runtime. The source namespace is product-neutral; existing packages using the
  former import IDs must be rebuilt and reviewed before a future deployment.
- **Optional product sources** — Builder, Automations, Dashboards and legacy
  content/CRUD sources and historical data are preserved outside live Core.
  Adapting or completing them as independently installed products is separate work.
- **Immutable deployment** — versioned releases, persistent state outside the
  application tree, health checks, rollback and bounded release/backup
  retention.
- **OTA updates** — architecture-specific reproducible artifacts, validated
  manifests, Stable/Beta/Test channels, cached read-only background checks,
  maintenance-window enforcement and explicit administrator approval. Full-profile
  updates execute the verified target artifact's installer from a root-private
  snapshot, with versioned preflight and persistent failure diagnostics.
- **Shared frontend bootstrap** — cached runtime configuration and public
  extension discovery shared by routing, translations and extension consumers,
  with single-flight requests, bounded timeouts and failure cooldowns. HTTP
  interceptors do not perform discovery or replay uncertain mutations.
- **Optional installation peers** — encrypted installation identity, verified
  HTTPS enrollment with separate local consent and receiver approval, limited
  status sharing, revocation and durable retries. Peer v2 binds an opaque
  application intent and exact consent revision/hash to proofs and approval;
  changing the selection stops export until reapproval. No cloud command authority.

## Architecture

```text
Browser
   |
   v
Core API + SQLite  <---->  Runtime and compiled extension artifacts
   |
   | authenticated device protocol
   v
Agent  <---->  hardware drivers and local capabilities

Provisioning selects the device role.
The immutable updater activates releases and preserves rollback state.
```

The Core does not hardcode concrete extensions. Routes, navigation, widgets
and data contracts are discovered from validated package metadata. The Agent
is the hardware boundary; browser code and generated extensions do not access
devices directly.

The administrative static web host lives in `components/admin_web/` and starts
with `python -m components.admin_web`. It serves the unchanged `frontend/dist/`
artifact; the Vue frontend remains in `frontend/`. The installed unit is still
`3mm-web.service`. Source component names describe responsibilities, not the
product brand. See the [service layout](deployment/systemd/README.md).

Shared wire envelopes live in `packages/platform_wire/`; validated protocol
models and their theme defaults live in `packages/protocol/`. These are source
namespaces, not new service or database identities. Current native packages
include explicit minimal file lists, not every component or shared package.
Provisioning lives in `packages/provisioning/`, and the public application SDK
is in `packages/application_sdk/`. Administrative Web, Public Web, Setup,
Platform Runtime and privileged system workers each own a subtree under
`components/`. Optional AI clients and CRUD helpers stay in
`libraries/{ai_clients,crud}`; they are not Core dependencies or release payloads.

This prototype source reorganization changes Python and public UI import names;
there are no old-name adapters. Rebuild current application packages against the
new source before deploying it, then use the normal exact-build review. Existing
approvals are not transferred to different code. Independent application source
repositories and already installed devices are not changed by this cleanup.

Cosmetic defaults are centralized in `config_templates/product.json`: product
name, default page/header text, setup labels, logo and favicon. Saved localized
site/header settings and selected theme assets still take precedence. Development
defaults are in `config_templates/development.json`; existing environment and
explicit configuration overrides remain available. Changing presentation does
not rename installed service/path IDs, module IDs, SQL tables, signing domains
or the trusted update repository.

Core source is grouped by responsibility. HTTP handlers live beside the domain
they serve, rather than in separate flat `routes/`, `services/` and `utils/` trees:

```text
backend/
  accounts/       users, login sessions, roles and human access
  applications/   management, authority, runtime, resources, commands,
                  connectors, events, tasks, relational data, files,
                  public web, delegations, kiosks, queries and sessions
  appearance/     theme packages, assets and customization
  artifacts/      package inspection, compiled UI and provenance
  devices/        registry, pairing, capabilities, commands, telemetry and updates
  installation/   installation identity and verified peer relationships
  localization/   data-only language packages and translations
  sessions/       shared interactive-session transport and execution adapters
  settings/       installation settings and their existing CRUD helpers
  storage/        engine/session helpers and public asset storage
  system/         control, recovery, diagnostics, audit, backups and updates
  db/             shared ORM registration; persisted identities stay unchanged
  alembic/        explicit schema migrations and retained recovery history
components/       independently packaged service entrypoints and system workers
packages/         shared protocol, wire, provisioning and public application SDK
frontend/         administrative Vue interface and separate extension compiler
libraries/        optional application-owned AI and CRUD helpers
modules/          independently reviewed examples and extension packages
deployment/       immutable artifact, installer, health and rollback tooling
tools/            local development, application authoring and verification
config_templates/ development defaults and cosmetic product metadata
docs/             current guides; obsolete material is marked under archive/
```

`backend/main.py` still composes routers. Privileged workers stay behind the
existing helper; grouping source does not grant hardware access or change HTTP
contracts, saved settings or database models. Package parents are inert, and
independently delivered components use explicit minimal inventories rather than
importing all of Core. Local caches and retained cleanup artifacts belong under
`.runtime/`; existing user data, development environments and IDE settings are not
deleted by source cleanup. The root keeps the main README, changelog, version,
project configuration and install/deploy entrypoints.

## Technology

- Python and FastAPI (release CI: Python 3.13; local beta.55 checks: Python 3.12)
- SQLAlchemy, Alembic and SQLite
- Vue 3, TypeScript, Vite, Pinia and Vue Router
- Bootstrap plus project CSS tokens and native Vue components
- systemd and NetworkManager on the Raspberry deployment
- pnpm for locked frontend release builds

## Local development

Recommended host tools:

- Python 3.13;
- Node.js 22;
- pnpm 10.13.1.

On Linux, macOS or WSL, start Core and the development frontend from the
repository root:

```bash
./tools/dev/start.sh
```

The launcher creates `backend/.venv`, starts Core on
`http://localhost:8887`, waits for health and starts Vite on
`http://localhost:5173`.

On Windows, prepare the backend once:

```powershell
py -3 -m venv backend\.venv
backend\.venv\Scripts\python -m pip install -r backend\requirements-dev.txt
```

Then run Core:

```powershell
backend\.venv\Scripts\python -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8887
```

In a second terminal, run the frontend:

```powershell
cd frontend
corepack enable
corepack prepare pnpm@10.13.1 --activate
pnpm install --frozen-lockfile
pnpm run dev
```

### Quality checks

From the repository root, first prepare the development dependencies (the Linux
launcher installs runtime dependencies only):

```bash
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt
pnpm --dir frontend install --frozen-lockfile
npm ci --prefix frontend/compiler --no-audit --no-fund
```

Then run the applicable groups from [Development checks](docs/DEVELOPMENT_CHECKS.md):

```bash
backend/.venv/bin/python -m pytest -q
backend/.venv/bin/python -m pytest -q deployment/tests packages/application_sdk/tests
backend/.venv/bin/python -m pytest -q tools/tests
pnpm --dir frontend run test:unit -- --run
pnpm --dir frontend run type-check
pnpm --dir frontend run build-only
```

On Windows, use `backend\.venv\Scripts\python` for the Python command.
Four Agent tests that assert Unix `0600` mode bits are expected to fail on
NTFS; the same paths are enforced and tested on Linux.
Run checks in a separate Linux test checkout/environment, not inside
`/opt/3mm/current`. Root/systemd/opt-in skips are separate acceptance gates,
not successful test cases; never run the entire suite with sudo to hide them.

### Standalone Agent

Run an isolated development Agent with a persistent identity:

```bash
backend/.venv/bin/python -m agent \
  --data-dir .runtime/agent \
  --name local-agent \
  --role standalone
```

The Agent listens on `127.0.0.1:8890` by default:

- `/health`
- `/ready`
- `/api/v1/agent/hello`
- `/api/v1/agent/inventory`

Use `./tools/dev/agents.sh` to start two independent mock devices.

## Raspberry Pi

For the Standalone pilot, use the [tagged stable installer](docs/INSTALLATION_GUIDE.md#standalone-pilot-latest-stable-core-to-a-monitor-quote).
The one-command alternative uses the bootstrap from `main` to select a published
stable **package**, not a build from the checkout:

```bash
wget -qO- https://raw.githubusercontent.com/ldobranov/3mm/main/install.sh | sudo bash
```

Git is not required on the Raspberry Pi. The bootstrap selects the latest
published Stable artifact for the device architecture, installs its reviewed APT
dependencies, verifies its size and SHA-256 digest, runs the read-only host
preflight and starts the immutable installer as a detached systemd job. This
allows installation over Wi-Fi without tying the job to its SSH observer.

On a fresh installation the standard command preserves the current Ethernet or
Wi-Fi network under host management. Open `http://<device-LAN-IP>:8895/setup`
from the same network to finish setup. It does not install NetworkManager or
switch Wi-Fi to an access point just because a Wi-Fi adapter is present.
To explicitly choose the managed setup-AP path instead:

```bash
wget -qO- https://raw.githubusercontent.com/ldobranov/3mm/main/install.sh | sudo bash -s -- -ap
```

On an unprovisioned AP-capable device this may disconnect Wi-Fi SSH. Join
`3mm Setup XXXX`; the fallback portal is `http://10.42.0.1:8895/setup`.
Without a usable AP adapter, managed setup remains reachable over the LAN.
`-ap` (`--ap`) is the short form of `--network-backend network-manager`.
The advanced `--network-backend host|network-manager` option remains available;
conflicting `-ap` and explicit `host` options are refused.

Updates without a network override preserve the stored backend, role and data.
Neither `-ap` nor reinstallation resets a provisioned device or forces it into
an access point. Temporary AP access on a configured managed device is a
separate explicit control in Settings.

Use `--channel beta` or `--channel test` only when deliberately installing a
prerelease. Stable uses GitHub's latest published stable release, never a
fallback to an old Beta. `--tag vX.Y.Z[-suffix]` pins one exact published release
and infers its channel unless `--channel` or `THREE_MM_CHANNEL` was explicitly
set; an explicit channel/tag mismatch is refused, not silently replaced.

Header navigation starts empty. Administrators choose links in Settings → Menu
Configuration and can remove every link or delete the last menu. Core and installed
application routes remain available through Ctrl+K; Settings is also at `/settings`.
The bootstrap downloads published artifacts; unpublished local changes require
a separately prepared local package.

For a **Raspberry Pi Zero W Hub**, use the same full-profile bootstrap on
32-bit Raspberry Pi OS Trixie with Python 3.13 and the distribution's Node.js/npm.
Starting with 0.3.8, it selects the ARMv6 Hub artifact, installs the host build
prerequisites for Python packages, and validates the bundled UI compiler before
switching releases. Choose **Hub** in Setup. This is separate from the minimal
Node profile below; changing an installed profile in place is not supported.

### Minimal Node / Raspberry Pi Zero W

Fleet beta.21 adds a minimal Node profile for **Zero W ARMv6 with
Raspbian 13 / Python 3.13**. It installs Agent and shared Setup/recovery, not Core,
the application database or npm. After a release containing Node assets is published:

```bash
wget -qO- https://raw.githubusercontent.com/ldobranov/3mm/main/install.sh | sudo bash -s -- --profile node
```

This command is **not available in beta.19 or earlier**; beta.20 published no assets. It requires
the new bootstrap and `3mm-node-manifest.json` release asset. Other Node
architectures/Python versions are rejected rather than compiling on-device.
The standard Node command also keeps the existing network. Add `-ap` only for
managed setup Wi-Fi on fresh media; that path may disconnect Wi-Fi SSH. Setup
only offers the Node role. Local enrollment and administrator approval are available
through the optional Fleet extension; installing Node is not completed pairing.
There is no permanent Node administration page. The optional Fleet extension
provides a Hub-side Node runtime OTA interface; trust bootstrap is described below.
See [Node installation](docs/NODE_INSTALLATION.md) for scope and verification.

### Updating a paired Hub and Zero

First keep a verified pre-upgrade backup and update a disposable VM.
Built-in encrypted backup/restore is Standalone-only; a Hub requires an independent
recoverable VM snapshot/export, not an unsupported Hub backup/restore claim.
Select **Stable** in `/system/updates` to review the current release. Pending
relational checkpoints block encrypted backup/restore and are not repaired by
an update; preserve evidence rather than repeating a failed operation blindly.
For a reproducible manual Full update, use the [stable installer block](docs/INSTALLATION_GUIDE.md#standalone-pilot-latest-stable-core-to-a-monitor-quote)
and record its printed tag. To select the **same release** on the Zero, download
the installer from that recorded tag and use `--profile node --tag` followed by
the exact tag. Do not resolve “latest” again between paired devices.
Crossing the 0.3.11 source-layout
boundary requires the [console procedure](docs/INSTALLATION_GUIDE.md#one-time-upgrade-to-the-neutral-source-layout),
not the old Node OTA validator. On compatible versions, use the reviewed remote
Agent update control when its trust and target requirements are met. Provisioned
upgrades preserve identity and pairing; do not use Master reset to update.
Updating a Fleet application ZIP alone does not update Core or the Zero Agent.
Follow the
[GPIO configuration guide](docs/FLEET_GPIO_CONFIGURATION.md) before enabling outputs.
The signed Node OTA path requires an explicit one-time Hub key trust bootstrap;
see [Node update scope and acceptance](docs/FLEET_NODE_OTA.md). Fleet 0.1.7
exposes prepare and explicit install controls, while Core remains the source of truth.
Already paired, signed-update-capable Nodes with a verified Hub key pin can be
updated from Fleet instead of SSH. Unknown outcomes must be reviewed, not replayed.
The new Node check reports the latest release and confirmed Hub OTA history;
manual upgrades without that history remain unknown, not automatically up to date.

The Raspberry host password is
requested only by `sudo` and is never a command argument or repository value.

On a clean Full installation, create the administrator in Setup as described
above. An update preserves existing users and passwords.

The tested deployment uses an immutable layout:

```text
/opt/3mm/current  -> /opt/3mm/releases/<release-id>
/opt/3mm/previous -> last rollback release
/var/lib/3mm      -> persistent application and device state
```

Start with the
[Raspberry Pi first-boot procedure](docs/RASPBERRY_PI_FIRST_BOOT.md). It covers
preflight, installation, setup Wi-Fi, administrator bootstrap, Agent pairing
and smoke checks. The normal installer performs backup, migration, atomic
activation, health verification and rollback.

For local updates to an already provisioned Raspberry, use Windows PowerShell
from this checkout (WSL `Ubuntu-26.04`, Python, Node/npm and Git are required):

```powershell
.\deploy.ps1 -Action Prepare  # local checks/build; no device connection
.\deploy.ps1 -Action Prepare -WithAgent # include the independently pinned Agent
.\deploy.ps1                  # prepare/reuse, transfer, detached install + logs
.\deploy.ps1 -Action Status
.\deploy.ps1 -Action Logs
```

The default target is `raspberry@rasp-3mm.local`, ARM64 / Python 3.13; override
`-SshHost`, `-Architecture`, `-PythonVersion` or `-WslDistribution` as needed.
SSH/sudo passwords are entered at their normal prompts. No Git publication,
version change, application grants or network reconfiguration is implied.
The installed frontend origin is preserved. This wrapper updates an existing
full installation; use the one-command first-boot installer for a clean OS.
Agent changes require `-WithAgent` during preparation. This selection is sealed
in the ready kit, so `-Action Deploy -Bundle <folder>` applies both updates.
After Core installation, its constrained release environment builds Agent from
the checked sources; the standard service-component update verifies the running
identity and retains independent rollback. Agent configuration is preserved.
An Agent failure marks the rollout failed even if Core succeeded; inspect
Status/Logs before another action. Other independently pinned components and
application instances are not repinned by this option.

Ready kits and check evidence live in `.runtime/deploy/artifacts/<content-key>`.
Frontend output/dependencies, checks and native build wheels are cached against
their inputs and environment; changed inputs invalidate the relevant evidence.
An installed native host with the exact sources, dependencies and target is
reused. The device still creates independent release environments and runs the
normal backup/health/rollback installer. A first preparation costs more than a
repeat; timings are recorded instead of promising a fixed deployment time.

Without cached evidence, preparation runs all Python check groups and frontend
checks. A developer may supply reviewed `-TestPaths @('path/to/test.py', ...)`
for a bounded local change. That scope is recorded as targeted and can be reused
only for the same code/dependencies/environment; a different explicit selection
runs separately. Published release gates remain unchanged. `-Bundle <directory>`
validates and deploys an exact previously prepared kit without rebuilding it.
Ctrl+C/disconnecting closes the observer; systemd continues the install. Repeating
the same kit observes its existing job. Failed or uncertain jobs require status/log
inspection and are never automatically replayed. Completion is
`3mm update succeeded`; the installer's earlier message alone is insufficient.

On wired-only hosts, fresh Setup is available over the LAN; the operator chooses
the role. See [wired-only installation](docs/INSTALLATION_GUIDE.md#wired-only-linux-and-ubuntu-under-windows-wsl).

On a provisioned device, open the application at `http://<device-ip>/` or
`http://<hostname>.local/`. Port `8080` remains available for compatibility.
The [network recovery guide](docs/NETWORK_RECOVERY.md) covers manual setup
Wi-Fi, the optional five-minute offline trigger and the phone captive portal.
The [device administration guide](docs/DEVICE_ADMINISTRATION.md) documents
public navigation, restart and the exact factory-reset boundary.
The [backup and restore guide](docs/BACKUP_AND_RESTORE.md) explains local
recovery and how to keep a password-protected `.3mmrecovery` file away from
the device for failed-SD-card recovery. The
[diagnostics guide](docs/DIAGNOSTICS.md) records the redaction boundary.

Do not treat the development HTTP deployment or open setup-only access point
as the final production security boundary. TLS, marketplace trust and stronger
isolation for third-party executable extensions remain future production work.

## Releases and updates

The source version is stored in [VERSION](VERSION). Releases use immutable
annotated semantic-version tags and publish:

- `aarch64`, `armv7l` and `x86_64` archives;
- `3mm-update-manifest.json`;
- a separate ARMv6 Node archive and `3mm-node-manifest.json`;
- `SHA256SUMS`.

Stable releases use the Stable channel, `-test...` prereleases use Test and
other prereleases use Beta. The updater verifies release identity, checksum,
architecture, dependencies and preflight conditions before it can ask for
explicit administrator approval. Administrators can opt into cached background
catalog checks with persisted retry backoff. A daily maintenance window can
gate installation; applying outside it requires a separate explicit override.
Background checks never download or install a release.

Since beta.42, full-profile artifacts include their own versioned deployment
contract and required-file declaration. The privileged updater revalidates the
approved official bytes, freezes a private archive/installer snapshot and checks
installer syntax before dependency changes. Unknown contracts fail closed;
legacy artifacts retain a compatible minimum. Release metadata and Manifest v1,
the dependency allowlist, explicit approval, immutable layout and rollback owner
remain unchanged. Node updates use their existing separate workflow.

The final approval dialog shows the installed version and the exact verified
version to install separately. Fresh installed-release metadata takes precedence
over an older cached catalog check; unknown metadata is not replaced by the target.

See the [changelog](CHANGELOG.md) for user-visible changes and the
[release guide](docs/RELEASING.md) for the maintainer workflow.

### Installing a visual theme

After updating Core to beta.37, upload your separate v1/v2 theme ZIP through
**Extensions**, enable it, then select it in **Settings → Theme Customization**
and apply. Enabling a package or updating Core does not select a new theme.
Concrete themes are not included in the Core release archives or release assets.

Since beta.38, refresh waits for appearance initialization before showing the
application shell and pages. A brief neutral loading screen prevents the default
layout from appearing first. Waiting is limited to eight seconds; unavailable
resources fall back safely, retaining the browser's saved mode and language.

Since beta.39, **Theme Customization** owns layout, density, button/card variants
and header colors, with Save, Discard and Reset controls. Changes are scoped to
the exact theme version or built-in appearance; theme ZIPs remain immutable.
**Header Customization** owns translated text and the logo. Personal light/dark
mode remains separate. Uploaded settings images use persistent
`/var/lib/3mm/core/uploads/settings`, retaining their public URLs across updates
and participating in portable backup/restore.

Since beta.40, installed themes also expose their supported color parameters in
Theme Customization: 11 legacy colors for v1, 17 semantic colors for v2. Edit
light/dark palettes independently, preview before Save, discard or restore a
palette. V2 changes must retain readable contrast. Overrides are version-scoped;
the original ZIP and built-in colors are preserved. Public uploaded logos are
served on the same web origin on ports 80/8080, including when reopened for editing.

The v2 shell preserves data-driven navigation, translations and access rules;
legacy screens and extensions are not automatically redesigned. If installed
styling becomes unusable, sign in as an administrator and open
`/settings/ui-preview?recovery=1`, then choose **Use built-in permanently**.
This clears only the theme selection, not saved settings or application data.
Since beta.41, Theme Customization combines layout/color controls with live
component samples using the selected package's actual design and local font.
Optional `customization_options` in a v2 package declares which bounded variants
and colors are editable; omitted declarations preserve older packages' controls.
Packages using that new field require beta.41 or newer Core. Changes remain
version-scoped and are persisted only by **Save appearance**.

**Preview theme** can temporarily load another enabled package without changing
the installation selection; Cancel restores the selected appearance. Apply that
package before editing its saved controls. Preview assets require administrator
access; public serving remains selected-only. Theme ZIPs remain separate uploads,
not Core release assets. Ordinary `/settings/ui-preview` bookmarks redirect to
the integrated editor; the explicit recovery URL above remains independent.

An idle tab retains its last verified theme, preferences and loaded resources if
appearance refresh fails. A verified deselection or disabled/corrupt package still
uses built-in fallback. This does not repair DNS/network outages or make a fresh
offline browser capable of fetching missing resources.

Since beta.43, DashboardList, Extensions, Settings and Display Editor use the
shared semantic controls. The Display Editor is a palette/canvas/properties
workspace with sequential mobile sections and local canvas scrolling. Dynamic
widgets/editors, owner checks, API payloads and unsaved drafts remain supported.
`@platform/ui/v1` is the separate [public extension UI contract](docs/EXTENSION_UI_V1.md),
not a new Application SDK version. The optional UI-only reference source is in
`modules/ui-reference`; build/upload its ZIP separately. It is not auto-installed.
Extended live restart, rollback and portable-theme recovery checks remain separate.

Beta.43 also preserves explicit frontend origins and custom allowed browser
origins on console/UI upgrades, adding localhost/127.0.0.1 on ports 80/8080.
Invalid/wildcard policies fail before services stop; full-profile activation
checks local browser CORS as well as readiness. See the
[installation guide](docs/INSTALLATION_GUIDE.md). Node policy remains unchanged.

## Documentation

| Document | Purpose |
| --- | --- |
| [Product master plan](docs/MASTER_PLAN.md) | Local-first product sequence and optional central extensions |
| [Architecture plan](docs/ARCHITECTURE_PLAN.md) | System boundaries and target architecture |
| [Platform-neutral Nodes plan](docs/PLATFORM_NEUTRAL_NODES_PLAN.md) | C0–C14 shared device, transport, authority and capability contracts |
| [Device transport boundary](docs/PLATFORM_NEUTRAL_C10.md) | C10 logical operations, HTTP adapter and non-HTTP proof |
| [Versioned capability contracts](docs/PLATFORM_NEUTRAL_C11.md) | C11 exact versions, bounded schemas and pre-dispatch compatibility checks |
| [Device authority and lifecycle](docs/PLATFORM_NEUTRAL_C12_C13.md) | C12/C13 installation pins, release/recovery and separate reset policies |
| [Capability configuration and health](docs/PLATFORM_NEUTRAL_C14.md) | C14 supported offers, Core-owned selection, fresh availability and compatible dispatch |
| [Wired-only VM installer](docs/INSTALLER_VM_RECOVERY.md) | Standalone first boot, service groups, safe activation and rollback |
| [Node regression baseline](docs/PLATFORM_NEUTRAL_C0.md) | Existing Linux Agent behavior, focused test gate and limitations |
| [Platform-neutral inventory](docs/PLATFORM_NEUTRAL_C1.md) | Schema 2, legacy compatibility, Agent configuration and Fleet adoption |
| [Project rules](docs/PROJECT_RULES.md) | Compatibility, safety and development rules |
| [Users and access](docs/ACCESS_CONTROL.md) | Roles, groups, scoped permissions and extension delegation handoff |
| [Roadmap](docs/ROADMAP.md) | Milestones and remaining work |
| [Raspberry baseline](docs/RASPBERRY_PI_BASELINE.md) | Physical device baseline and measurements |
| [First boot](docs/RASPBERRY_PI_FIRST_BOOT.md) | Repeatable Raspberry installation and provisioning |
| [Network recovery](docs/NETWORK_RECOVERY.md) | Port 80, hostname access, setup AP and Wi-Fi recovery |
| [Device administration](docs/DEVICE_ADMINISTRATION.md) | Menu audiences, restart and factory reset |
| [Backup and restore](docs/BACKUP_AND_RESTORE.md) | Local snapshots, portable recovery and restore safety |
| [Core asset storage](docs/CORE_ASSET_STORAGE.md) | Persistent public assets outside immutable releases |
| [Redacted diagnostics](docs/DIAGNOSTICS.md) | Support bundle contents and secret exclusions |
| [Production security guidance](docs/PRODUCTION_SECURITY_GUIDE.md) | Two-origin TLS/bootstrap, administrator policy, rotation and remaining acceptance |
| [Release compatibility](docs/RELEASE_COMPATIBILITY_AND_MIGRATION.md) | Persistent state, migration boundaries and remaining M15 work |
| [Extension lifecycle](docs/EXTENSION_LIFECYCLE.md) | Package, version and data lifecycle |
| [Theme Platform plan](docs/THEME_EXTENSION_PLAN.md) | Theme lifecycle, browser activation and remaining acceptance stages |
| [Theme extension v1](docs/THEME_EXTENSION_V1.md) | Closed light/dark token contract and shared Extensions upload |
| [Theme Platform v2 plan](docs/THEME_PLATFORM_V2_PLAN.md) | V0–V7 delivery and remaining live recovery acceptance |
| [Public extension UI v1](docs/EXTENSION_UI_V1.md) | Versioned shared controls, CSS tokens and reviewed compiled UI boundary |
| [Theme Design API 2](docs/THEME_DESIGN_API_V2.md) | Shared tokens, component variants, shell modes and compatibility |
| [Theme extension v2](docs/THEME_EXTENSION_V2.md) | Package/asset validation, lifecycle, loader and recovery |
| [Embedded Nodes extension plan](docs/EMBEDDED_NODES_EXTENSION_PLAN.md) | Deferred firmware/extension work outside Core |
| [Runtime extension v1](docs/RUNTIME_EXTENSION_V1.md) | Declarative extension contract |
| [Compiled extension v1](docs/COMPILED_EXTENSION_V1.md) | Reviewed Vue compilation boundary |
| [Application development](docs/APPLICATION_DEVELOPMENT.md) | Current developer and AI workflow: public imports, owned data, rights, UI, checks and separate installation approval |
| [Official Note starter / CAP21](modules/application-starter/README.md) | Create a distinct project, preview scenarios and check/build an exact package |
| [Application extension v1 plan](docs/APPLICATION_EXTENSION_V1_PLAN.md) | Planned trusted business-service and integration boundary |
| [Extension Platform v2 plan](docs/EXTENSION_PLATFORM_V2_CORE_PLAN.md) | Milestone 20 scope, accepted WP4 and other remaining work packages |
| [Extension Platform test Beta](docs/EXTENSION_PLATFORM_V2_BETA_ACCEPTANCE.md) | beta.54 scope, retained recovery evidence and bounded live smoke checks |
| [M21 interactive sessions](docs/M21_CORE_INTERACTIVE_SESSIONS_PLAN.md) | Common session contract, scoped opt-in local profile and remaining remote/live gates |
| [Local Terminal trial](docs/M21_LOCAL_TERMINAL_TEST.md) | beta.55 / Terminal 1.0.2 setup, separate M20 grants and installed-VM acceptance |
| [beta.55 release notes](docs/RELEASE_NOTES_0.3.0-beta.55.md) | Prepared release scope, complete local check results and publication boundary |
| [beta.56 preparation record](docs/RELEASE_NOTES_0.3.0-beta.56.md) | Historical streaming/cleanup repair and accepted WP4 scope; installed Terminal remained unaccepted |
| [beta.57 release notes](docs/RELEASE_NOTES_0.3.0-beta.57.md) | Stabilization, setup/recovery, Node/local relay, application consent and cleanup; upgrade and device trials |
| [0.3.1 release notes](docs/RELEASE_NOTES_0.3.1.md) | Core/SDK resource contracts, tasks, product extraction, invocation performance and independent-component upgrade boundaries |
| [0.3.2 release notes](docs/RELEASE_NOTES_0.3.2.md) | Local read-only application composition, explicit M20 query consent, independent Runtime/host requirements and release boundaries |
| [Relational upgrade and recovery](docs/EXTENSION_PLATFORM_V2_RELATIONAL_UPGRADE.md) | Local candidate adoption, explicit migration, confirmation and partial-restore flow |
| [Private application files](docs/EXTENSION_PLATFORM_V2_PRIVATE_FILES.md) | Exact file grants, signed SDK operations, limits and recovery evidence |
| [Relational storage contract](docs/EXTENSION_PLATFORM_V2_RELATIONAL_STORAGE_CONTRACT.md) | Prepared-runtime foundation and remaining database lifecycle gates |
| [WP4 closure audit](docs/EXTENSION_PLATFORM_V2_WP4_CLOSURE_AUDIT.md) | Historical source audit and dated implementation evidence |
| [WP4 closeout record](docs/EXTENSION_PLATFORM_V2_WP4_CLOSEOUT.md) | Reconciled outcomes and recorded functional completion |
| [Final WP4 acceptance](docs/EXTENSION_PLATFORM_V2_WP4_FINAL_ACCEPTANCE.md) | Owner acceptance on 2026-10-21, real test evidence and explicit limits |
| [Application commands and passage](docs/APPLICATION_COMMANDS.md) | Scoped SDK commands, crash/restore safety and correlated sensor evidence |
| [Application job scheduler](docs/APPLICATION_JOB_SCHEDULER.md) | Interval scheduling, bounded concurrency and unknown-outcome recovery |
| [Installation identity v1](docs/INSTALLATION_IDENTITY_V1.md) | Stable identity, bounded proofs, backup and clone boundaries |
| [Installation peers v1](docs/INSTALLATION_PEER_V1.md) | SDK 1.2 consent, enrollment, status projection and HTTPS acceptance |
| [Installation peers v2](docs/INSTALLATION_PEER_V2.md) | SDK 1.3 verified intent, exact consent review and reapproval boundaries |
| [Module Manifest v2](docs/MODULE_MANIFEST_V2.md) | Package envelope and identities |
| [OTA update plan](docs/OTA_UPDATE_PLAN.md) | Update architecture and acceptance stages |
| [Platform stability acceptance](docs/PLATFORM_STABILITY_ACCEPTANCE.md) | Target-owned updater, shared bootstrap and pending real-device checks |
| [Release guide](docs/RELEASING.md) | Versioning, publication and verification |
| [Fleet GPIO configuration](docs/FLEET_GPIO_CONFIGURATION.md) | Compatible updates and one safe output without SSH |
| [Fleet Node OTA](docs/FLEET_NODE_OTA.md) | Signed Hub approval, Node trust and independent installation outcomes |
| [Fleet business plan](docs/FLEET_BUSINESS_PLAN.md) | Local-first delivery before optional cloud and paid functions |

Milestone reports in `docs/MILESTONE_*_REPORT.md` retain the detailed
acceptance evidence behind the current implementation.
