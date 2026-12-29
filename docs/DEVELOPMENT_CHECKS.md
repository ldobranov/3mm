# Development checks and commit policy

Choose checks from changed behavior and its consumers. Repeating a passed check
without changed inputs is not additional progress. A commit is not a release.

## Authoring reference check

To exercise the official data references in a separate Linux directory, pack
the working source and use the archive path printed by the first command.
Run the second command as an ordinary Linux user in a checkout. It requires
an already verified environment matching those dependencies and Python version:

```bash
python -m tools.dev_lab pack --with-libraries
python -m tools.dev_lab run --archive /path/to/source.tar --profile app-authoring-references --reuse-env-only
```

The profile checks the authoring index, library behavior and a real packaged
report/notification worker (including permission withdrawal and deferred
delivery). Its result directory contains the source and dependency identifiers,
test log and JUnit XML. It does not install apps, grant access on a device,
or contact the Pi; it is not a replacement for a particular app's UI/build or
hardware acceptance. Without the matching environment it stops before installing
anything. Omitting `--reuse-env-only` opts into the ordinary dependency setup.

## Isolated publisher UI acceptance (G4, opt-in)

Use the independent UI project's matching G4 test driver and an empty,
private, throwaway directory shared by both processes. Set
`THREE_MM_G4_DIR` to that directory in both shells (use each OS's own
absolute path). Run as a non-root Linux user with nginx and openssl:

```sh
python -B -m pytest -s -q -p no:cacheprovider backend/tests/test_publisher_acceptance.py
```

After `READY`, within 100 seconds launch the UI test from its separate
source root with `THREE_MM_FRONTEND_DIR` set to the Core frontend directory:

```sh
node "$THREE_MM_FRONTEND_DIR/node_modules/vitest/vitest.mjs" run --config tests/vitest.config.mjs tests/g4.test.ts
```

Require both processes to pass (not skip). Use a new directory on retry;
do not commit the request/response files. The driver mounts the real Vue
admin component in jsdom and calls the Core SDK. The file bridge maps its
test UI identity to an approved fixture and uses FastAPI TestClient with
test-only sessions. Inventory and unrelated service settings are fixtures.
An unavailable optional provider is expected. No real DNS, tunnels or
device access. Linux uses a temporary SQLite database, signed guest app,
Unix-socket TLS edge, local peers and two loopback HTTP servers. Only the
two exact delegated test endpoints are mapped after policy checks. Restart
covers the edge, destination listeners, adapter, observer and UI remount,
not an OS reboot. This is not a packaged release or a physical LAN test.

For G4.3 use a **disposable** copy of the 1.8.0 UI test tree. From its
root apply `git apply /absolute/path/to/3mm/backend/tests/g43-ui.patch`
to adapt the G4 driver (never apply in the independently maintained project).
Use the same procedure with `THREE_MM_G43_DIR` instead of `THREE_MM_G4_DIR`
and `backend/tests/test_publisher_setup.py -k empty_to_gateway` instead
of the G4 Python file. Keep the UI test filename `tests/g4.test.ts`.
Start with an empty state and catalog: the full installer's provisioner
creates the slot; only the Core form can initialize it in this scenario.
TLS is loopback-only on a random test port. The unit manager, OS identities,
helper transport and admin health probe are doubles. Separately run
`deployment/tests/test_publisher_peer.py` for unit verification and the
sealed credential exchange. Neither substitutes for booting a fresh OS.

## Local work

| Change | Local checks |
| --- | --- |
| Documentation | Diff, whitespace and affected links; no runtime suite/build |
| Bounded Python fix | Changed behavior and direct consumers/regressions |
| Frontend logic/layout | Relevant tests, applicable type-check/build, visual review |
| Auth, SDK/API, runtime | Affected integration, compatibility, denial/revocation |
| Schema or installer | Relevant migration/upgrade/rollback checks |
| Broad integration/release | Full applicable suites; retain release gates |

The two project guides read by the authoring example index are also tool
inputs. Editing one selects the authoring/tool checks and invalidates that
cached result, without scheduling Core runtime or frontend checks for prose.

Main frontend dependency edits must keep both `package-lock.json` and
`pnpm-lock.yaml` consistent with `package.json`. The deployment preparation's npm
cache does not prove the pnpm installation used by CI. Validate in a clean
frontend directory with Node 22 and pnpm 10.13.1 using the CI commands:

```bash
pnpm install --frozen-lockfile
pnpm run test:unit --run
pnpm run type-check
pnpm run build-only
```

Python integration tests that compile real application UI use the compiler in
the current checkout. With Node 22 available, install its separate locked
toolchain before running those tests:

```bash
npm ci --prefix frontend/compiler --no-audit --no-fund
```

Keep fixture paths checkout-relative; a developer's `/var/tmp` compiler/cache is
not a CI prerequisite. CI's Python job and Release install this toolchain
explicitly, without replacing real compilation with a fake compiler or a skip.
The Python-to-TypeScript consent/provider checks use esbuild from this same
locked toolchain. CI runs them and the real Command Probe integration module
before the broad Python group so setup fails early; the full selected suite
still runs.

From the root, using the project's Python environment:

```powershell
python -m pytest -q backend/tests/test_application_checkpoints.py
python tools/checks.py
python tools/checks.py --paths README.md docs/WORKING_STATE.md
python tools/checks.py --base origin/main
python tools/checks.py --run
python tools/checks.py --full --run
```

The first command is an example, not a universal gate. The planner prints commands
by default; execution requires `--run` and stops at the first failure. It does not
install dependencies, stage, commit or publish. `--paths` is a planning preview.
Without a base it includes staged, unstaged and untracked paths. With `--base`,
it compares that commit with `--head` (HEAD by default), excluding dirty files.
Choose the comparison intentionally; do not include unrelated user work.

## Automatic CI selection: conservative first version

- Documentation-only changes skip runtime suites; frontend-only changes run
  frontend checks. Mixed changes retain every applicable group.
- Test-only Python edits select their containing suite. Fixtures, migrations,
  configuration and production Python retain **all existing Python suites**.
  Narrower production groups need an actual consumer/dependency audit.
- Unknown inputs, locks, workflow/selection-tool changes, and unavailable bases
  select every group. Renames select both old and new paths.
- Push/PR comparisons require a successful CI run for the exact base commit.
  Failed, cancelled, pending or unknown bases and Actions API errors select full
  checks. The verified comparison base is carried into Python execution, so the
  runner cannot silently narrow a full plan against the original failed base.
- Plan failure fails the existing Python/frontend check jobs; it cannot yield
  successful skipped gates. Manual CI runs select all groups.
- Tags use Release's full gates rather than duplicating ordinary CI. Release
  adds tooling self-checks; no existing release gate is removed.

This schedules components; it is not a complete dependency graph. Use full checks
when a change crosses these groups or its dependencies are uncertain.

For a verified dev-lab snapshot that will run frontend checks, use
`python tools/dev_lab.py pack --with-frontend`. The default `pack` stays minimal
for Python checks and omits the main frontend. The opt-in still excludes
node_modules, build/coverage/cache output and private environment/key/data files.

For checks that build an application using an optional shared library, add
`python tools/dev_lab.py pack --with-libraries`. This includes verified library
source in the isolated snapshot, not in Core requirements or its installed
runtime. Default snapshots still omit libraries; private/generated/path guards
remain enforced. Do not skip consumer checks or install an optional library into
Core to compensate for a missing snapshot input.

The Python integration group includes optional `libraries/ai_clients/tests`,
`libraries/crud/tests` and `libraries/data_tools/tests`; their source-path setup
is test-only and does not install these libraries into Core. CRUD renderer tests use the existing frontend
toolchain with `vitest run --config libraries/crud/tests/vitest.config.mjs`.
Empty `.3mm-source-only` markers in individual `modules/<name>` or
`libraries/<name>` directories exclude preserved product/optional source from
release payloads. Runtime dependencies cannot use a marker to evade required-file
validation. `retired_` table names are reserved for explicit recovery migrations,
outside live Core ORM ownership; never use autogenerate to erase that evidence.

## Requested commits and reuse

Start application authoring with [Building applications](APPLICATION_DEVELOPMENT.md)
and the project's own `AGENTS.md`. For the bounded CAP21 pure-Python application profile, use
`python -m tools.extension_dev init NEW_DIRECTORY --module-id org.example.app --name "Example" --route /example`,
then `preview NEW_DIRECTORY` and `check NEW_DIRECTORY --output OUTPUT_OUTSIDE_PROJECT/app.zip`
through that same module. These are local authoring actions, not upload or grant
approval. Existing Python/Node/Vue/compiler dependencies are required; no dependency
installation is implicit. The example guide is `modules/application-starter/README.md`.
Guard checks live in `tools/tests/test_application_project.py`,
`test_application_scaffold.py`, `test_application_preview.py` and
`test_extension_dev.py`. The common command runs the project's Python/scenario/UI
checks, packaged public-SDK SQLite migration lifecycle, strict types and actual
compiler; do not repeat the main frontend build
for an unchanged toolchain. Mock scenarios are not live authority conformance;
reuse the separate `backend/tests/test_application_starter.py` integration evidence
only while its relevant service/contracts/Core/SDK inputs remain unchanged.
The migration probe executes the exact wheel's declared factory in a bounded
local subprocess with disposable data; it never starts the service. Gate tests
are `tools/tests/test_application_migrations.py` plus runner refusal/publication
coverage. Current-plan prefix upgrades and reopen are not proof of compatibility
with real older databases; application-specific migration fixtures remain needed.

`python -m tools.extension_dev catalog [PROJECT]` is read-only local JSON
inspection of current public model schemas, source identities, errors and limits;
an optional project uses the real package validator without executing app code.
Use `tools/tests/test_application_catalog.py` and `test_application_catalog_cli.py`
plus affected CLI/scaffold consumers. A schema/catalog inspection is not executed
project verification, installed authority or provider readiness. No main frontend
build or live-device actions are needed for a catalog-only change.

The current CAP21 completion adds `generate-client PROJECT [--replace]` and
`check PROJECT --previous-archive OLD_ZIP --output NEW_ZIP`. Project configuration
may declare `generated_client`, `type_tests` and standalone `upgrade_fixture`.
The generated client must match current declarations before any executed checks;
upgrade verification runs old/candidate exact wheels on fixture-seeded disposable
data in separate bounded processes. No previous ZIP is an explicit `not_requested`,
not historical-data acceptance. Check generator/upgrade/controller/scaffold/CLI
tests together, then run the actual common workflow including a schema-changing
previous-package example. The generator's separate real TypeScript/one-dispatch
acceptance cases require `THREE_MM_CLIENT_TOOLCHAIN_ACCEPTANCE=1` and the existing
frontend toolchain; missing tools fail that opt-in run. Ordinary Python tooling
tests need no Node and must not pretend to have performed those acceptance cases.
CI's existing frontend job also runs the starter UI/client tests and its dedicated
strict type configuration using the already installed locked dependencies. Release
runs both that example gate and the explicit real generated-client toolchain cases.
Existing Core permission/revoke integration remains separate from project mocks.

`python -m tools.extension_dev compare OLD_ZIP NEW_ZIP [--json]` is the local
package-review step. It validates both exact ZIPs with current Core package rules
and compares declarations without running code. `test_application_package_review.py`
covers real package differences, same-version conflicts and CLI refusal/no API
access. Neither static comparison nor unchanged declarations prove migration
success or current approvals. No runtime suite or frontend build is needed for a
change limited to this read-only reviewer and its CLI dispatch.

1. Review the exact intended/staged diff; preserve unrelated/generated files.
2. Reuse identifiable passed checks for unchanged content, dependencies and
   environment. Run only missing checks or those invalidated by a later edit.
3. Keep environment limits explicit. A Windows skip is not a Linux/POSIX pass.
4. Commit the agreed scope. Push, version bumps, tags and releases are separate.

Never bypass hooks/required checks or call a targeted run full coverage.
After failures, repair within scope and rerun affected checks. Record unrelated
defects for later unless they demonstrably block the result.

The local `deploy.ps1` preparation caches exact source/dependency/environment
evidence and frontend builds. An explicit reviewed `-TestPaths` selection is
recorded as targeted; another explicit selection gets separate evidence. The
last successful selection can be reused for unchanged inputs during local
deployment. Without previous evidence, all Python groups run in their existing
separate processes, plus tooling and frontend checks. This does not replace
published release gates. Controller checks: `python -m pytest -q
tools/tests/test_deploy.py`; Windows wrapper command doubles:
`pwsh -NoProfile -File tools/tests/test_deploy_powershell.ps1` (no network).
Explicit Agent rollout (`-WithAgent` at preparation) additionally uses the normal
service-component artifact/update/probe path; include affected Agent checks and
`deployment/tests/test_service_component.py` when validating its delivery.

## Small handoff

For the optional native Note recovery rehearsal, run
`TEST_NATIVE_NOTE_USER_SYSTEMD=1 python -m pytest -q backend/tests/test_recovery_native_note.py`
on a **disposable Linux workstation**, as a non-root user with a running
user-service manager and the matching locked UI compiler described above.
The protected case checks the real compiled build and a fresh review at the
destination; it uses fixture accounts and no physical resources. The test creates randomly named, short-lived user
services for the example app only, uses private temporary state and test
keys, and checks both successful restore and rollback. The default test run
uses separate native subprocesses instead. Neither variant restarts the
system services on an installed device or tests login via the browser.

For CAP11's optional image profile, install
`deployment/application-media-requirements.txt` in a disposable Linux test
environment and run the media SDK/HTTP/worker/snapshot checks. A missing-provider
skip is not image-provider conformance. Test its native host artifact with
`--image-provider` in a clean interpreter; Pillow is not a Core dependency.
The SQL recovery/upgrade tests that validate file preimages also cover media
manifests. Their isolated root driver needs a public-code source directory
traversable by its disposable non-root migration UID; a 0700 frozen source
directory causes environment-only worker-import failures. Do not weaken
production namespace/key permissions to repair that test environment.

Update the existing WORKING_STATE.md at meaningful handoffs, not every command:
`checked content/base | command/scope | environment | result | limits`.

A commit hash alone is insufficient for dirty work. Identify the checked content
and subsequent relevant edits. Do not relabel historical totals as new runs.
Keep long logs out of the handoff; consult history only for a specific question.
