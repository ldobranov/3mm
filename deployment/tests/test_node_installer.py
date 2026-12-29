"""Run bounded installer shell sections with command doubles, never real services.

These are profile regression tests, not Linux clean-install/rollback acceptance.
"""
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest


SCRIPT = (Path(__file__).parents[1] / 'install-systemd.sh').read_text(encoding='utf-8')
BASH = (
    'C:/Program Files/Git/bin/bash.exe'
    if Path('C:/Program Files/Git/bin/bash.exe').is_file() else None
) or shutil.which('bash')
pytestmark = pytest.mark.skipif(BASH is None, reason='Bash is required')


def run(source):
    # Bytes prevent Windows subprocess from translating shell stdin to CRLF.
    result = subprocess.run([BASH, '--noprofile', '--norc'],
                            input=('set -Eeuo pipefail\n' + source).encode(),
                            capture_output=True, timeout=10)
    return subprocess.CompletedProcess(result.args, result.returncode,
                                       result.stdout.decode(), result.stderr.decode())


def section(start, end):
    return SCRIPT[SCRIPT.index(start):SCRIPT.index(end)]


def quiescence_function():
    return section('stop_runtime_services() {', 'install_units() {')


def rollback_function():
    return (section('discard_input_archive() {', 'fail() {')
            + section('rollback() {', 'if [[ -L $current_link ]]; then'))


@pytest.mark.parametrize('commit_ok,discard_ok', [(True, False), (True, True), (False, True)])
def test_input_cleanup_is_not_an_installation_outcome(commit_ok, discard_ok):
    # Exercise the real end of the installer for both profiles, without touching
    # a service, input archive or release pointer. A real commit failure still rolls back.
    finish = SCRIPT[SCRIPT.index('log "Verifying the transitioned active components"'):]
    result = run(section('log() {', 'fail() {') + f"""
release_archive='reviewed kit.tar.gz'
previous_release=''
release_dir='/unused/local-release'
test_fail_after_health=0
runtime_services=(core)
always_on_services=(helper)
trap 'echo ROLLBACK; exit 68' ERR
component_transition() {{
  echo "transition:$1"
  if [[ $1 == commit ]]; then return {0 if commit_ok else 1}; fi
}}
rm() {{
  [[ $# == 3 && $1 == -f && $2 == -- && $3 == "$release_archive" ]] || exit 69
  echo DISCARD
  return {0 if discard_ok else 1}
}}
systemctl() {{ :; }}
""" + finish)
    if not commit_ok:
        assert result.returncode == 68 and 'ROLLBACK' in result.stdout
        assert 'Deployment succeeded' not in result.stdout
    else:
        assert result.returncode == 0, result.stderr
        assert 'Deployment succeeded' in result.stdout and 'ROLLBACK' not in result.stdout
        assert result.stdout.count('DISCARD') == 1
        assert ('leaving it in place' in result.stderr) == (not discard_ok)


@pytest.mark.parametrize('profile,listing', [
    ('full', ''),
    ('node', ''),
    ('full', '3mm-core.service not-found inactive dead missing'),
    ('full', '3mm-core.service loaded active running Core\n'
             '3mm-application-extension@0123456789abcdef01234567.service loaded active running App'),
    ('node', '3mm-agent.service loaded active running Agent'),
    # A removed unit definition does not prove its existing process is stopped.
    ('full', '3mm-core.service not-found active running Core'),
])
def test_installer_stops_only_existing_runtime_without_rejecting_clean_install(profile, listing):
    expected = [line.split()[0] for line in listing.splitlines()
                if line.split()[1:4] != ['not-found', 'inactive', 'dead']]
    result = run(
        f'install_profile={profile}\ntest_listing={shlex.quote(listing)}\n'
        f'test_existing={shlex.quote(" " + " ".join(expected) + " ")}\n'
        + section('runtime_services=(', 'previous_release=""') + '''
log() { :; }
fail() { echo "$*" >&2; return 1; }
systemctl() {
  case "$1" in
    is-active|is-enabled) return 3 ;;
    list-units) printf '%s\\n' "$test_listing" ;;
    stop)
      shift
      for unit in "$@"; do
        [[ $test_existing == *" $unit "* ]] || return 5
        printf 'stopped %s\\n' "$unit"
      done
      ;;
    *) return 1 ;;
  esac
}
''' + quiescence_function()
        + section('log "Stopping services and backing up persistent state"',
                  'install -d -o root -g root -m 0700 "$backup_root"')
        + '\nprintf "safe-to-copy\\n"\n'
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [*[f'stopped {unit}' for unit in expected], 'safe-to-copy']


@pytest.mark.parametrize('failure', ['query', 'stop'])
def test_runtime_query_or_stop_failure_blocks_state_copy_even_without_errexit(failure):
    # Actual rollback uses set +e: the function must propagate errors itself.
    result = run(f'test_failure={failure}\n' + '''
install_profile=full
runtime_services=(3mm-core.service)
fail() { echo "$*" >&2; return 1; }
systemctl() {
  case "$1" in
    list-units)
      [[ $test_failure != query ]] || return 1
      printf '3mm-core.service loaded active running Core\\n'
      ;;
    stop) echo attempted-stop; return 1 ;;
  esac
}
''' + quiescence_function() + '''
set +e
stop_runtime_services
result=$?
[[ $result -ne 0 ]] || echo unsafe-copy
exit "$result"
''')
    assert result.returncode != 0
    assert 'unsafe-copy' not in result.stdout
    assert ('attempted-stop' in result.stdout) == (failure == 'stop')


def test_shell_syntax():
    result = subprocess.run([BASH, '-n'], input=SCRIPT.encode(),
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    bootstrap = (Path(__file__).parents[2] / 'install.sh').read_text()
    result = subprocess.run([BASH, '-n'], input=bootstrap.encode(),
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('missing', [None,
    'components/__init__.py', 'components/admin_web/__init__.py',
    'components/admin_web/__main__.py', 'components/admin_web/server.py',
    'components/public_web/__init__.py', 'components/public_web/__main__.py',
    'components/public_web/server.py', 'components/public_web/webhook_pilot.py',
    *('components/platform_runtime/' + name + '.py' for name in
      ('__init__', '__main__', 'server', 'public_web', 'events', 'responses', 'connector_worker', 'connector_execute', 'tasks')),
    *('components/setup/' + name + '.py' for name in
      ('__init__', '__main__', 'captive_portal', 'cli', 'config', 'main', 'product', 'provision', 'schemas')),
    'config_templates/product.json', 'components/setup/requirements.txt', 'components/setup/static/setup.html',
    'backend/devices/__init__.py', 'backend/devices/hardware_interfaces.py',
    *('backend/artifacts/' + name + '.py' for name in
      ('__init__', 'api', 'packages', 'inspection', 'code_scope', 'compiled_ui', 'provenance')),
    *('backend/appearance/' + name + '.py' for name in ('__init__', 'api', 'packages', 'customization', 'assets')),
    'backend/accounts/__init__.py',
    *('backend/applications/runtime/' + name + '.py' for name in
      ('__init__', 'gateway', 'platform', 'invocations', 'responses', 'health', 'identity', 'status', 'peers', 'status_probe')),
    *('backend/applications/resources/' + name + '.py' for name in ('__init__', 'discovery', 'providers')),
    *('backend/applications/commands/' + name + '.py' for name in ('__init__', 'broker', 'discovery', 'rebinding', 'passage')),
    *('backend/applications/connectors/' + name + '.py' for name in ('__init__', 'broker', 'transport', 'secrets')),
    *('backend/applications/events/' + name + '.py' for name in ('__init__', 'broker', 'publication', 'api')),
    *('backend/applications/tasks/' + name + '.py' for name in ('__init__', 'broker', 'schedules', 'api')),
    'backend/applications/operations_api.py',
    *('backend/sessions/' + name + '.py' for name in ('__init__', 'broker', 'transport', 'gateway', 'agent', 'discovery', 'acceptance', 'api')),
    *('backend/applications/sessions/' + name + '.py' for name in ('__init__', 'browser', 'local', 'remote', 'authority', 'runtimes', 'api')),
    *('backend/applications/files/' + name + '.py' for name in ('__init__', 'authority', 'transfers', 'api')),
    *('backend/applications/public_web/' + name + '.py' for name in ('__init__', 'routes', 'transport', 'guests', 'webhook_admission')),
    *('backend/applications/delegations/' + name + '.py' for name in ('__init__', 'service', 'api')),
    *('backend/applications/kiosks/' + name + '.py' for name in ('__init__', 'service', 'api')),
    *('backend/applications/queries/' + name + '.py' for name in ('__init__', 'configuration', 'transport')),
    'backend/applications/checkpoints.py',
    *('backend/applications/relational/' + name + '.py' for name in
      ('__init__', 'authority', 'lifecycle', 'registration', 'candidate', 'activation', 'activation_recovery',
       'reactivation', 'boot', 'startup', 'admin_worker', 'upgrade', 'upgrade_confirmation', 'upgrade_rollback',
       'upgrade_admin', 'upgrade_cli', 'recovery', 'recovery_confirmation', 'namespace_recovery', 'preparation_recovery')),
    *('backend/devices/pairing/' + name + '.py' for name in ('__init__', 'api', 'service', 'enrollment')),
    *('backend/devices/platform/' + name + '.py' for name in ('__init__', 'api', 'service')),
    *('backend/devices/updates/' + name + '.py' for name in
      ('__init__', 'api', 'delivery_api', 'catalog', 'approval', 'delivery', 'execution')),
    *('backend/settings/' + name + '.py' for name in ('__init__', 'api', 'crud')),
    *('backend/system/audit/' + name + '.py' for name in ('__init__', 'api', 'retention')),
    *('backend/storage/' + name + '.py' for name in ('__init__', 'engine', 'sessions', 'public_assets')),
    'backend/system/components.py', 'backend/accounts/bootstrap.py', 'backend/localization/service.py',
    *('backend/applications/authority/' + name + '.py' for name in
      ('__init__', 'access', 'context', 'policy', 'subjects', 'keys', 'review', 'sources',
       'management', 'inspection', 'admin', 'metadata', 'policy_reviews', 'tasks', 'composition')),
    *('backend/installation/' + name + '.py' for name in
      ('__init__', 'identity', 'session_tls', 'status_binding', 'projection', 'peer_read_sources',
       'peer_listing', 'peers', 'api')),
    *('backend/devices/telemetry/' + name + '.py' for name in ('__init__', 'ingest_api', 'events_api', 'state_api')),
    'backend/devices/modules/templates.py',
    *('backend/devices/modules/template_data/' + name + '.json' for name in
      ('character-display.mock', 'character-display.pcf8574-2row', 'character-display.pcf8574-4row',
       'gpio-input.gpiod', 'gpio-input.mock')),
    *('backend/accounts/' + name + '.py' for name in ('passwords', 'tokens', 'dependencies', 'users_api')),
    *('backend/accounts/access/' + name + '.py' for name in
      ('__init__', 'api', 'sources', 'groups_api', 'roles_api', 'permissions_api')),
    *('backend/accounts/sessions/' + name + '.py' for name in ('__init__', 'api', 'refresh', 'policy')),
    *('backend/devices/features/' + name + '.py' for name in ('__init__', 'api', 'service')),
    *('backend/devices/modules/' + name + '.py' for name in ('__init__', 'lifecycle', 'authority')),
    *('backend/devices/registry/' + name + '.py' for name in ('__init__', 'api', 'read', 'online')),
    *('backend/devices/' + name + '.py' for name in ('operations', 'authority', 'auth', 'http', 'body_limit')),
    *('backend/devices/commands/' + name + '.py' for name in ('__init__', 'api', 'queue', 'notifier')),
    *('backend/devices/capabilities/' + name + '.py' for name in ('__init__', 'api', 'state_api', 'registry')),
    *('backend/localization/' + name + '.py' for name in ('__init__', 'api', 'packages')),
    'backend/applications/__init__.py',
    *('backend/applications/management/' + name + '.py' for name in
      ('__init__', 'configuration', 'requirements', 'staging', 'provenance',
       'api', 'access_api', 'connector_api', 'ui_admin_api', 'host_inventory', 'lifecycle', 'consent',
       'lifecycle_consent', 'connector_settings')),
    'config_templates/host_inventory.json',
    'components/system_runtime/__init__.py',
    *('components/system_runtime/' + name + '.py' for name in (
        'activate', 'services', 'install_profile', 'managed_access', 'managed_security', 'managed_services',
        'route_publisher', 'domain_setup', 'destinations', 'destination_pool', 'destination_listener',
        'destination_policy', 'publisher_setup', 'publisher_edge', 'publisher_peer')),
    'deployment/prepare_publisher.py',
    'deployment/systemd/3mm-managed-device-routes.service',
    'deployment/systemd/3mm-route-edge.service',
    'deployment/systemd/3mm-route-listener.service',
    'deployment/systemd/3mm-route-observer.service',
    'deployment/component_transition.py',
    'packages/__init__.py', 'packages/platform_wire/__init__.py',
    'packages/platform_wire/event_delivery.py', 'packages/platform_wire/task_time.py',
    'packages/protocol/__init__.py', 'packages/protocol/theme_design_defaults.json',
    'packages/application_sdk/__init__.py',
    'packages/provisioning/__init__.py', 'packages/provisioning/network_recovery.py',
    'packages/provisioning/network_helper.py', 'packages/provisioning/setup_access_point.py',
    'backend/system/__init__.py', 'backend/system/control.py', 'backend/system/network_recovery/__init__.py',
    'backend/system/network_recovery/api.py', 'backend/system/network_recovery/service.py',
    *('backend/system/backups/' + name + '.py' for name in ('__init__', 'api', 'service')),
    *('backend/system/updates/' + name + '.py' for name in
      ('__init__', 'api', 'releases', 'policy', 'staging', 'platform_runtime', 'components_api', 'components')),
    *('backend/system/diagnostics/' + name + '.py' for name in
      ('__init__', 'api', 'failures', 'operations', 'workspace', 'bundle', 'alerts'))])
def test_full_installer_requires_domain_and_web_files_before_starting_services(tmp_path, missing):
    declaration = section('required_files=(', 'for required_file in "${required_files[@]}"; do')
    listed = run('install_profile=full\n' + declaration + '\nprintf "%s\\n" "${required_files[@]}"\n')
    assert listed.returncode == 0, listed.stderr
    for name in listed.stdout.splitlines():
        if name != missing:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
    result = run(
        f'release_dir={shlex.quote(str(tmp_path))}\ninstall_profile=full\n'
        'fail() { echo "$*" >&2; exit 1; }\n'
        + declaration
        + section('for required_file in "${required_files[@]}"; do',
                  'if [[ $install_profile == full ]]; then\nif [[ ! -d $release_dir/frontend/dist/assets ]]')
        + '\nprintf "validated\\n"\n'
    )
    assert (result.returncode == 0) == (missing is None), result.stderr
    if missing is not None:
        assert f'{missing} is required' in result.stderr
        assert 'validated' not in result.stdout


@pytest.mark.parametrize('missing',[None,'packages/__init__.py','packages/protocol/__init__.py',
                                    'deployment/component_transition.py',
                                    'components/system_runtime/__init__.py',
                                    *('components/system_runtime/' + name + '.py' for name in
                                      ('activate','services','install_profile')),
                                    'packages/protocol/node_updates.py','packages/protocol/theme_design_defaults.json',
                                    'packages/provisioning/__init__.py','packages/provisioning/network_recovery.py',
                                    'packages/provisioning/network_helper.py','packages/provisioning/setup_access_point.py',
                                    'components/__init__.py',
                                    *('components/setup/'+name+'.py' for name in
                                      ('__init__','__main__','captive_portal','cli','config','main','product','provision','schemas')),
                                    'components/setup/requirements.txt','components/setup/static/setup.html'])
def test_node_installer_requires_neutral_protocol_closure_before_starting_services(tmp_path,missing):
    declaration=section('required_files=(', 'for required_file in "${required_files[@]}"; do')
    listed=run('install_profile=node\ninstalled_units=()\n'+declaration+'\nprintf "%s\\n" "${required_files[@]}"\n')
    assert listed.returncode==0,listed.stderr
    for name in listed.stdout.splitlines():
        if name!=missing:
            path=tmp_path/name;path.parent.mkdir(parents=True,exist_ok=True);path.touch()
    result=run(f'release_dir={shlex.quote(str(tmp_path))}\ninstall_profile=node\ninstalled_units=()\n'
        'fail() { echo "$*" >&2; exit 1; }\n'+declaration
        +section('for required_file in "${required_files[@]}"; do',
                 'if [[ $install_profile == full ]]; then\nif [[ ! -d $release_dir/frontend/dist/assets ]]')
        +'\nprintf "validated\\n"\n')
    assert (result.returncode==0)==(missing is None),result.stderr
    if missing is not None:
        assert f'{missing} is required' in result.stderr
        assert 'validated' not in result.stdout


@pytest.mark.parametrize('profile', ['full', 'node'])
@pytest.mark.parametrize('backend', ['host', 'network-manager'])
def test_bootstrap_installs_network_packages_only_for_explicit_management(profile, backend):
    bootstrap = (Path(__file__).parents[2] / 'install.sh').read_text()
    package_selection = bootstrap[bootstrap.index('THREE_MM_BOOTSTRAP_PACKAGES=('):bootstrap.index('[[ -z $requested_tag ||')]
    result = run(f'THREE_MM_DEFAULT_CHANNEL=stable\nTHREE_MM_NETWORK_BACKEND={backend}\n'
        f'set -- --profile {profile} --network-backend {backend}\n' + package_selection
        + '\nprintf "%s\\n" "${THREE_MM_BOOTSTRAP_PACKAGES[@]}"\n')
    assert result.returncode == 0, result.stderr
    packages = result.stdout.splitlines()
    assert ('network-manager' in packages) == (backend == 'network-manager')
    assert ('dnsmasq-base' in packages) == (backend == 'network-manager')
    assert ('nodejs' in packages) == (profile == 'full')


@pytest.mark.parametrize('installer', ['bootstrap', 'immutable'])
@pytest.mark.parametrize('stored,override,marker,expected', [
    (None, '', '', 'network-manager'),
    (None, 'host', '', 'host'),
    ('host', '', '', 'host'),
    ('network-manager', '', '', 'network-manager'),
    ('', '', '', 'host'),
    (None, '', 'current', 'host'),
    (None, '', 'provisioning', 'host'),
    ('host', 'network-manager', '', 'network-manager'),
    ('network-manager', 'host', '', 'host'),
    (None, 'invalid', '', None),
])
def test_network_default_keeps_public_bootstrap_on_lan_and_preserves_upgrades(
    tmp_path, installer, stored, override, marker, expected,
):
    environment = tmp_path / '3mm.env'
    current = tmp_path / 'current'
    if stored is not None:
        environment.write_text(f'THREE_MM_NETWORK_BACKEND={stored}\n')
    if marker == 'current':
        current.symlink_to(tmp_path / 'previous-release', target_is_directory=True)
    if marker == 'provisioning':
        (tmp_path / 'provisioning').mkdir()
    if installer == 'bootstrap':
        bootstrap = (Path(__file__).parents[2] / 'install.sh').read_text()
        source = bootstrap[bootstrap.index('if [[ -z $network_backend && -f /etc/3mm/3mm.env'):
                           bootstrap.index('[[ -z $requested_tag ||')]
        source = source.replace('/etc/3mm/3mm.env', environment.as_posix()).replace(
            '/opt/3mm/current', current.as_posix()).replace('/var/lib/3mm', tmp_path.as_posix())
        # Public bootstrap explicitly passes host even to older immutable artifacts.
        # The internal installer retains its existing direct-call default.
        if stored is None and not override:
            expected = 'host'
    else:
        source = section('network_backend=${THREE_MM_NETWORK_BACKEND:-}', 'ai_master_key_file=')
    result = run(
        f'network_backend={shlex.quote(override)}\n'
        f'THREE_MM_NETWORK_BACKEND={shlex.quote(override)}\n'
        f'environment_file={shlex.quote(environment.as_posix())}\n'
        f'current_link={shlex.quote(current.as_posix())}\n'
        f'state_root={shlex.quote(tmp_path.as_posix())}\n'
        + 'THREE_MM_BOOTSTRAP_PACKAGES=()\nfail() { echo "$*" >&2; exit 1; }\n'
        + source + '\nprintf "backend=%s\\n" "$network_backend"\n'
    )
    if expected is None:
        assert result.returncode != 0
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == f'backend={expected}'


@pytest.mark.parametrize('profile', ['full', 'node'])
def test_profile_selects_only_its_units(profile):
    result = run(f'install_profile={profile}\n' +
                 section('runtime_services=(', 'previous_release=""') +
                 '\nprintf "%s\\n" "${installed_units[@]}"\n')
    assert result.returncode == 0, result.stderr
    units = result.stdout.splitlines()
    assert '3mm-agent.service' in units and '3mm-setup.service' in units
    assert '3mm-setup-local.service' in units
    assert ('3mm-core.service' in units) == (profile == 'full')
    assert ('3mm-update-helper.service' in units) == (profile == 'full')
    assert ('3mm-application-extension@.service' in units) == (profile == 'full')
    assert ('3mm-public-web.socket' in units) == (profile == 'full')
    assert ('3mm-public-web.service' in units) == (profile == 'full')
    for publisher in ('3mm-managed-device-routes', '3mm-route-listener', '3mm-route-edge', '3mm-route-observer'):
        assert (publisher + '.service' in units) == (profile == 'full')
    assert ('3mm-node-recovery.service' in units) == (profile == 'node')


def test_publisher_unit_conflict_before_install(tmp_path):
    preflight = section('# Do not adopt an operator unit', 'if [[ $install_profile == node && -z $previous_release ]]')
    source = """install_profile=full
previous_release=""
publisher_units=(3mm-route-edge.service)
systemctl() { return 1; }
""" + preflight.replace('/etc/systemd/system', shlex.quote(tmp_path.as_posix()))
    assert run(source).returncode == 0
    existing = tmp_path / '3mm-route-edge.service'
    existing.write_text('operator')
    result = run(source)
    assert result.returncode == 1 and 'unmanaged publisher unit' in result.stderr
    assert existing.read_text() == 'operator'


@pytest.mark.parametrize(('profile', 'architecture'), [('full', 'aarch64'), ('full', 'armv6l'), ('node', 'armv6l')])
def test_dependency_branch_and_validation_order(profile, architecture):
    # Replace only the interpreter command with a shell function. No venv or
    # dependencies are installed by this bounded test.
    source = section('log "Creating the release-specific Python environment"',
                     'log "Stopping services and backing up persistent state"')
    source = source.replace('"$release_dir/.venv/bin/python"', 'test_python')
    result = run(f'install_profile={profile}\narchitecture={architecture}\n' + '''
release_dir=/test/release
deploy_home=/test/home
npm_cache=/test/npm
environment_file=/test/env
ai_master_key_file=/test/old-key
database=/test/db
device_hostname=test-host
frontend_origin=http://localhost
log() { :; }
python3() { printf 'python3 %s\\n' "$*"; }
test_python() { printf 'python %s\\n' "$*"; }
npm() { printf 'npm %s\\n' "$*"; }
component_transition() { printf 'transition %s\\n' "$*"; }
fail() { return 1; }
''' + source)
    assert result.returncode == 0, result.stderr
    assert result.stdout.index('--check-only') < result.stdout.index('transition prepare')
    if profile == 'node':
        assert '--only-binary=:all:' in result.stdout
        assert 'node-requirements.txt' in result.stdout
        assert result.stdout.index('-m pip check') < result.stdout.index('node_preflight.py')
        assert 'validate_profile_role' in result.stdout
        assert 'backend/requirements' not in result.stdout
        assert 'npm install' not in result.stdout
        assert 'armv6_ui_tools.py' not in result.stdout
    else:
        assert 'backend/requirements.txt' in result.stdout
        if architecture == 'armv6l':
            assert result.stdout.index('npm ci') < result.stdout.index('armv6_ui_tools.py install')
        else:
            assert 'npm install' in result.stdout
            assert 'armv6_ui_tools.py' not in result.stdout


def test_unverifiable_key_stops_before_runtime_plan_or_service_shutdown():
    source = section('log "Checking the runtime plan before stopping existing services"',
                     'log "Stopping services and backing up persistent state"')
    source = source.replace('"$release_dir/.venv/bin/python"', 'test_python')
    result = run('''
install_profile=full
release_dir=/test/release
environment_file=/test/env
ai_master_key_file=/test/old-key
database=/test/db
device_hostname=test-host
frontend_origin=http://localhost
log() { :; }
test_python() {
  if [[ $1 == '-' ]]; then echo 'unverifiable key' >&2; return 1; fi
  printf 'python %s\\n' "$*"
}
''' + source + '\necho must-not-continue\n')
    assert result.returncode != 0
    assert 'unverifiable key' in result.stderr
    assert 'components.system_runtime.install_bootstrap' not in result.stdout
    assert 'must-not-continue' not in result.stdout


def test_node_failed_dependency_check_stops_before_preflight():
    source = section('log "Creating the release-specific Python environment"',
                     'log "Stopping services and backing up persistent state"')
    source = source.replace('"$release_dir/.venv/bin/python"', 'test_python')
    result = run('''
install_profile=node
release_dir=/test/release
log() { :; }
python3() { :; }
test_python() {
  printf '%s\\n' "$*"
  if [[ "$*" == '-m pip check' ]]; then return 1; fi
}
''' + source + '\necho must-not-continue\n')
    assert result.returncode != 0
    assert 'node_preflight.py' not in result.stdout
    assert 'must-not-continue' not in result.stdout


def test_node_health_checks_do_not_consider_core():
    result = run('install_profile=node\n' +
                 section('verify_runtime() {', 'activate_runtime() {') + '''
systemctl() { [[ "$*" != 'is-active --quiet 3mm-setup-local.service' ]]; }
verify_endpoint() { printf '%s\\n' "$1"; }
verify_runtime
''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ['http://127.0.0.1:8890/ready',
                                          'http://127.0.0.1:8895/ready']


def test_failed_endpoint_cannot_be_hidden_by_later_health_during_rollback():
    result = run('install_profile=full\n' +
                 section('verify_runtime() {', 'activate_runtime() {') + '''
systemctl() { return 0; }
verify_endpoint() { [[ "$1" != 'http://127.0.0.1:8890/ready' ]]; }
# Rollback disables errexit, so explicit failure propagation is required.
set +e
verify_runtime
exit $?
''')
    assert result.returncode == 1


@pytest.mark.parametrize('namespace', ['components/system_runtime', 'three_mm_runtime'])
def test_activation_uses_selected_immutable_releases_own_launcher(tmp_path, namespace):
    selected = tmp_path / 'previous'
    launcher = selected / namespace / 'activate.py'
    launcher.parent.mkdir(parents=True)
    launcher.write_text('# selected release launcher\n')
    result = run(
        f'previous_release={shlex.quote(selected.as_posix())}\n'
        'release_dir=/different-candidate\n'
        'release_python() { printf selected_python; }\n'
        'verify_runtime() { printf "health %s\\n" "$1"; }\n'
        f'expected_source={shlex.quote(selected.as_posix())}\n'
        f'expected_launcher={shlex.quote(launcher.as_posix())}\n'
        + '''
fail() { printf '%s\\n' "$*" >&2; return 1; }
selected_python() {
  [[ $PYTHONPATH == "$expected_source" && $1 == "$expected_launcher" ]] || return 17
  printf 'selected-launcher %s\\n' "$*"
}
''' + section('activate_runtime() {', 'restore_runtime_units() {')
        + '\nactivate_runtime "$previous_release"\n'
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f'selected-launcher {launcher.as_posix()}',
        f'selected-launcher {launcher.as_posix()} --check-active',
        f'health {selected.as_posix()}',
    ]


def test_rollback_runtime_health_uses_previous_release_probe(tmp_path):
    selected = tmp_path / 'previous'
    candidate = tmp_path / 'candidate'
    result = run(
        f'previous_release={shlex.quote(selected.as_posix())}\n'
        f'release_dir={shlex.quote(candidate.as_posix())}\n'
        f'expected_source={shlex.quote(selected.as_posix())}\n'
        'install_profile=full\n'
        + '''
systemctl() { [[ "$*" == 'is-active --quiet 3mm-core.service' || "$*" == 'is-active --quiet 3mm-platform-runtime.service' ]]; }
verify_endpoint() { :; }
fail() { printf '%s\\n' "$*" >&2; return 1; }
release_python() {
  [[ $1 == "$expected_source" ]] || return 18
  printf selected_python
}
selected_python() {
  [[ $PYTHONPATH == "$expected_source" && $1 == "$expected_source/deployment/platform_runtime_component.py" && $2 == probe ]] || return 19
  printf 'previous-probe\\n'
}
''' + section('verify_runtime() {', 'activate_runtime() {')
        + '\nverify_runtime "$previous_release"\n'
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'previous-probe'


def test_missing_previous_activation_launcher_does_not_use_candidate(tmp_path):
    selected = tmp_path / 'previous'
    selected.mkdir()
    result = run(
        f'previous_release={shlex.quote(selected.as_posix())}\n'
        'release_dir=/different-candidate\n'
        'release_python() { printf selected_python; }\n'
        'verify_runtime() { echo forbidden-health; }\n'
        + '''
fail() { printf '%s\\n' "$*" >&2; return 1; }
selected_python() { echo forbidden-candidate-or-module; }
''' + section('activate_runtime() {', 'restore_runtime_units() {')
        + '\nactivate_runtime "$previous_release"\n'
    )
    assert result.returncode != 0
    assert 'forbidden-' not in result.stdout


def test_component_transition_preflight_and_journal_precede_stops_and_rollback_services():
    assert SCRIPT.index('component_transition prepare\n') < SCRIPT.index('log "Stopping services and backing up persistent state"')
    assert SCRIPT.index('component_transition switch\n') < SCRIPT.index('log "Preparing the independent Agent environment"')
    assert SCRIPT.index('component_transition verify\n') < SCRIPT.index('component_transition commit\n')
    rollback = section('rollback() {', 'trap rollback ERR')
    assert rollback.index('component_transition restore') < rollback.index('ln -sfnT "$previous_release" "$current_link"')
    assert rollback.index('component_transition restore') < rollback.index('install_units "$previous_release" 0')
    assert rollback.index('start_active_application_services "$previous_release"') < rollback.index('component_transition resume')
    assert 'if [[ -z $previous_release && ${component_transition_prepared:-0} -eq 1 ]]' in rollback


@pytest.mark.parametrize('action,opt_in,expected', [
    ('prepare', '0', False), ('prepare', '1', True), ('restore', '1', False), ('resume', '0', False),
])
def test_installer_transition_retry_is_explicit_and_prepare_only(action, opt_in, expected):
    function = section('component_transition() {', 'rollback() {')
    function = function.replace('"$release_dir/.venv/bin/python"', 'test_python')
    result = run(f'release_dir=/immutable/candidate\nprevious_release=/immutable/previous\ninstall_profile=full\n'
        f'THREE_MM_RETRY_ROLLED_BACK_TRANSITION={opt_in}\n'
        'test_python() { printf "%s\\n" "$@"; }\n' + function + f'\ncomponent_transition {action}\n')
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:2] == ['/immutable/candidate/deployment/component_transition.py', action]
    assert '--previous-source' in lines and '/immutable/previous' in lines
    assert ('--retry-rolled-back' in lines) == expected


def test_backup_preparation_still_precedes_full_unit_installation():
    assert SCRIPT.index('-m deployment.prepare_backup_storage') < SCRIPT.index('install_units "$release_dir"')


@pytest.mark.parametrize('profile', ['full', 'node'])
def test_first_boot_local_status_is_a_complete_health_checked_runtime(profile):
    result = run(f'install_profile={profile}\n' + '''
systemctl() { [[ "$*" == 'is-active --quiet 3mm-setup-local.service' ]]; }
verify_endpoint() { printf '%s\\n' "$1"; }
''' + section('verify_runtime() {', 'activate_runtime() {') + '\nverify_runtime\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'http://127.0.0.1:8895/ready'


def test_rollback_to_release_without_local_setup_removes_only_its_obsolete_unit():
    result = run('''
installed_units=(3mm-setup-local.service)
systemctl() { printf '%s\\n' "$*"; }
rm() { printf 'removed %s\\n' "$*"; }
install() { echo forbidden-install; return 1; }
fail() { echo "$*" >&2; return 1; }
''' + section('install_units() {', 'restore_database() {') + '\ninstall_units /missing-rollback-release 0\n')
    assert result.returncode == 0, result.stderr
    assert 'forbidden-install' not in result.stdout
    assert '3mm-setup-local.service' in result.stdout


def test_wired_preflight_and_gpio_group_precede_runtime_mutation():
    assert SCRIPT.index('groupadd --system gpio') < SCRIPT.index('install_units "$release_dir"')
    assert SCRIPT.index('--profile "$install_profile" --check-only') < SCRIPT.index('mutation_started=1')


@pytest.mark.parametrize('can_discard', [True, False])
def test_preflight_substitution_failure_is_cleaned_up_once_without_stopping_installed_services(can_discard):
    result = run('rm() { echo "discard attempted" >&2; return '+('0' if can_discard else '3')+'; }\n'+'''
set -Eeuo pipefail
mutation_started=0
release_created=0
environment_tmp=''
release_archive=/test/rejected-archive
stop_runtime_services() { echo 'forbidden service stop' >&2; }
''' + rollback_function() + '''
trap rollback ERR
selected=$(false)
echo 'forbidden activation'
''')
    assert result.returncode == 1 and 'forbidden' not in result.stderr + result.stdout
    assert result.stderr.count('before stopping services') == 1
    assert result.stderr.count('discard attempted') == 1
    assert ('leaving it in place' in result.stderr) == (not can_discard)
    assert 'restoring' not in result.stderr


def test_rollback_restores_actual_previous_units_without_replanning_setup():
    result = run('''
runtime_services=(3mm-core.service 3mm-web.service 3mm-agent.service 3mm-setup.service)
previous_enabled_units=(3mm-core.service 3mm-agent.service)
previous_active_units=(3mm-core.service 3mm-web.service 3mm-agent.service)
previous_release=/fixture-previous-release
systemctl() { printf '%s\\n' "$*"; }
activate_runtime() { echo forbidden-planner; return 1; }
verify_runtime() { echo health-verified; }
''' + section('restore_runtime_units() {', 'restart_always_on_services() {') + '\nrestore_runtime_units\n')
    assert result.returncode == 0, result.stderr
    assert 'enable 3mm-core.service 3mm-agent.service' in result.stdout
    assert 'start 3mm-core.service 3mm-web.service 3mm-agent.service' in result.stdout
    assert 'is-active --quiet 3mm-agent.service' in result.stdout
    assert 'forbidden-planner' not in result.stdout
    assert 'health-verified' in result.stdout


def test_node_environment_does_not_overwrite_hub_or_hardware_on_upgrade():
    source = section('if [[ $install_profile == full ]]; then\nupsert_environment DATABASE_URL',
                     'log "Switching the reviewed component pointer set while services are stopped"')
    result = run('''
install_profile=node
environment_backup_created=1
environment_tmp=/test/tmp
environment_file=/test/env
state_root=/test/state
upsert_environment() { printf '%s=%s\\n' "$1" "$2"; }
install() { :; }
rm() { :; }
''' + source)
    assert result.returncode == 0, result.stderr
    assert 'THREE_MM_AGENT_ROLE=node' in result.stdout
    for key in ('DATABASE_URL', 'THREE_MM_CORE_URL', 'THREE_MM_GPIO_DRIVER',
                'THREE_MM_IDENTIFIER_DRIVER', 'AI_SETTINGS_MASTER_KEY'):
        assert key not in result.stdout


@pytest.mark.parametrize('previous', ['', '/'])
def test_node_rollback_restores_previous_or_removes_fresh_units(previous):
    result = run(f'previous_release="{previous}"\n' + '''
install_profile=node
mutation_started=1
rollback_link_updated=0
release_created=0
environment_tmp=''
release_archive=/test/archive
release_dir=/test/new
current_link=/test/current
runtime_services=(3mm-agent.service 3mm-setup.service)
always_on_services=(3mm-node-recovery.service)
installed_units=("${runtime_services[@]}" "${always_on_services[@]}")
systemctl() { :; }
restore_database() { echo forbidden-database-restore; }
restore_environment() { echo restore-environment; }
ln() { echo restore-current-link; }
install_units() { echo restore-previous-units; }
restart_always_on_services() { echo restart-recovery; }
activate_runtime() { echo verify-previous-runtime; }
restore_runtime_units() { activate_runtime "$previous_release"; }
rm() { printf 'remove %s\\n' "$*"; }
''' + quiescence_function() + rollback_function() + '''
trap rollback ERR
false
''')
    assert result.returncode == 1
    assert 'restore-environment' in result.stdout
    assert 'forbidden-database-restore' not in result.stdout
    if previous:
        for step in ('restore-current-link', 'restore-previous-units',
                     'restart-recovery', 'verify-previous-runtime'):
            assert step in result.stdout
    else:
        assert '/etc/systemd/system/3mm-node-recovery.service' in result.stdout
        assert '/etc/systemd/system/3mm-agent.service' in result.stdout
        assert 'verify-previous-runtime' not in result.stdout



def test_full_profile_creates_separate_public_web_identity():
    source = section('if [[ $install_profile == full ]]; then\nif ! getent group 3mm-app',
                     'install -d -o root -g root -m 0755 "$install_root"')
    result = run('''
install_profile=full
state_root=/test/state
getent() { return 1; }
id() { return 1; }
groupadd() { printf 'groupadd %s\\n' "$*"; }
useradd() { printf 'useradd %s\\n' "$*"; }
usermod() { printf 'usermod %s\\n' "$*"; }
''' + source)
    assert result.returncode == 0, result.stderr
    assert 'groupadd --system 3mm-public' in result.stdout
    assert 'useradd --system --gid 3mm-public --home-dir /nonexistent --shell /usr/sbin/nologin 3mm-public' in result.stdout
    assert 'usermod -a -G 3mm-app,3mm-public,3mm-platform 3mm' in result.stdout


@pytest.mark.parametrize('failure', ['', 'query', 'stop', 'database', 'fence', 'environment'])
def test_full_rollback_fences_before_any_restart_and_fails_closed(failure):
    result = run(f'test_failure="{failure}"\n' + '''
install_profile=full
mutation_started=1
previous_release=/
rollback_link_updated=0
release_created=0
environment_tmp=''
release_archive=/test/archive
release_dir=/test/new
current_link=/test/current
runtime_services=(3mm-core.service 3mm-agent.service)
always_on_services=(3mm-update-helper.service)
installed_units=("${runtime_services[@]}")
fail() { echo "$*" >&2; return 1; }
systemctl() {
  if [[ $1 == list-units ]]; then
    [[ $test_failure != query ]] || return 1
    printf '3mm-core.service loaded active running Core\\n'
  else
    echo stop-runtime
    [[ $test_failure != stop ]]
  fi
}
restore_database() { echo restore-database; [[ $test_failure != database ]]; }
fence_rollback_authority() { echo fence-authority; [[ $test_failure != fence ]]; }
restore_environment() { echo restore-environment; [[ $test_failure != environment ]]; }
ln() { :; }
install_units() { :; }
restart_always_on_services() { echo restart-helper; }
restore_runtime_units() { echo restart-runtime; }
start_active_application_services() { echo restart-apps; }
rm() { echo cleanup; }
''' + quiescence_function() + rollback_function() + '''
trap rollback ERR
false
''')
    assert result.returncode == 1, result.stderr
    if failure:
        assert 'restart-' not in result.stdout
        assert 'cleanup' not in result.stdout  # Keep candidate and recovery evidence.
    else:
        assert result.stdout.index('restore-database') < result.stdout.index('fence-authority')
        assert result.stdout.index('fence-authority') < result.stdout.index('restart-runtime')
        assert result.stdout.index('restart-runtime') < result.stdout.index('restart-apps')


def test_full_rollback_uses_candidate_stdlib_recovery_not_previous_runtime(tmp_path):
    database = tmp_path / 'disposable.db'
    database.touch()
    result = run(f'database="{database.as_posix()}"\n' + '''
install_profile=full
release_dir=/test/new
python3() { printf '%s\\n' "$*"; }
''' + section('fence_rollback_authority() {', 'restore_environment() {') + '''
fence_rollback_authority
''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '/test/new/deployment/authority_recovery.py --reason deployment_rollback --allow-legacy'


@pytest.mark.parametrize('missing_backup', [False, True])
def test_actual_database_restore_propagates_failure_with_errexit_disabled(tmp_path, missing_backup):
    if not missing_backup:
        (tmp_path / '3mm.db').touch()
    result = run(f'backup_root="{tmp_path.as_posix()}"\n' + '''
database_backup_created=1
database_existed_before_deploy=1
database=/test/live.db
install() { echo failed-copy; return 1; }
rm() { echo unsafe-cleanup; return 0; }
''' + section('restore_database() {', 'fence_rollback_authority() {') + '''
set +e
restore_database
exit $?
''')
    assert result.returncode == 1, result.stderr
    assert 'unsafe-cleanup' not in result.stdout


@pytest.mark.parametrize('legacy', [False, True])
def test_release_python_succeeds_inside_actual_error_trap(tmp_path, legacy):
    release = tmp_path / 'release'
    executable = tmp_path / ('venv/bin/python' if legacy else 'release/.venv/bin/python')
    executable.parent.mkdir(parents=True)
    executable.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    executable.chmod(0o755)
    result = run(
        f'install_root={shlex.quote(tmp_path.as_posix())}\n'
        f'previous_release={shlex.quote(release.as_posix())}\n'
        + 'fail() { echo "$*" >&2; return 1; }\n'
        + section('release_python() {', 'restore_database() {') + '''
rollback_test() {
  local failure=$?
  trap - ERR
  set +e
  local selected
  selected=$(release_python "$previous_release")
  local selected_status=$?
  printf 'selected-status=%s\\nselected=%s\\n' "$selected_status" "$selected"
  exit "$failure"
}
trap rollback_test ERR
false
''')
    assert result.returncode == 1, result.stderr  # Keep the original deploy failure.
    assert 'selected-status=0' in result.stdout, result.stdout + result.stderr
    assert f'selected={executable.as_posix()}' in result.stdout


@pytest.mark.parametrize('query', ['one', 'none', 'failed', 'reset-failed', 'start-failed', 'inactive-first'])
def test_active_application_resume_inside_error_trap(tmp_path, query):
    database = tmp_path / 'fixture.db'
    database.touch()
    executable = tmp_path / '.venv/bin/python'
    executable.parent.mkdir(parents=True)
    executable.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    executable.chmod(0o755)
    source = section('start_active_application_services() {', 'rollback() {')
    source = source.replace('"$python_path" - "$database"', 'test_query - "$database"')
    result = run(
        f'database={shlex.quote(database.as_posix())}\n'
        f'install_root={shlex.quote(tmp_path.as_posix())}\n'
        f'previous_release={shlex.quote(tmp_path.as_posix())}\n'
        f'test_query_result={query}\n'
        + '''
install_profile=full
fail() { echo "$*" >&2; return 1; }
test_query() {
  cat >/dev/null
  case "$test_query_result" in
    one|reset-failed|start-failed) echo 3mm-application-extension@0123456789abcdef01234567.service ;;
    inactive-first)
      echo 3mm-application-extension@0123456789abcdef01234567.service
      echo 3mm-application-extension@abcdef0123456789abcdef01.service
      ;;
    none) return 0 ;;
    failed) echo unreadable-database >&2; return 1 ;;
  esac
}
systemctl() {
  printf 'systemctl %s\\n' "$*"
  if [[ $1 == start && $test_query_result == start-failed ]]; then return 1; fi
  if [[ $1 == reset-failed && $test_query_result == reset-failed ]]; then return 1; fi
  if [[ $1 == is-active && $test_query_result == inactive-first &&
        $3 == 3mm-application-extension@0123456789abcdef01234567.service ]]; then
    return 3
  fi
  return 0
}
'''
        + section('release_python() {', 'restore_database() {') + source + '''
rollback_test() {
  local failure=$?
  trap - ERR
  set +e
  start_active_application_services "$previous_release"
  local resumed=$?
  printf 'resumed=%s\\n' "$resumed"
  exit "$failure"
}
trap rollback_test ERR
false
''')
    assert result.returncode == 1, result.stderr
    if query in ('failed', 'reset-failed', 'start-failed', 'inactive-first'):
        assert 'resumed=1' in result.stdout
        if query == 'failed':
            assert 'unreadable-database' in result.stderr
            assert 'systemctl ' not in result.stdout
        elif query == 'reset-failed':
            assert 'systemctl start' not in result.stdout
        elif query == 'start-failed':
            assert 'systemctl is-active' not in result.stdout
        else:
            assert 'Active application service did not become active:' in result.stderr
            assert 'is-active --quiet 3mm-application-extension@abcdef0123456789abcdef01.service' not in result.stdout
    else:
        assert 'resumed=0' in result.stdout, result.stdout + result.stderr
        assert ('systemctl start 3mm-application-extension@0123456789abcdef01234567.service'
                in result.stdout) == (query == 'one')
    if query not in ('none', 'failed'):
        assert 'systemctl reset-failed --all [3]mm-application-extension@0123456789abcdef01234567.service' in result.stdout
    else:
        assert 'systemctl reset-failed' not in result.stdout


def test_agent_environment_filters_core_secrets_and_keeps_host_settings(tmp_path):
    original=tmp_path/'core.env';original.write_text('DATABASE_URL=private\nAI_SETTINGS_MASTER_KEY=private\nJWT_SECRET=private\nTHREE_MM_AGENT_ROLE=node\nTHREE_MM_CORE_URL=https://hub.example\nTHREE_MM_GPIO_DRIVER=gpiod\nTHREE_MM_GPIO_INPUTS=1,2\nTHREE_MM_PROVISIONING_DATA_DIR=/state\n')
    with original.open('a') as stream:
        stream.write('THREE_MM_CHARACTER_DISPLAY_DRIVER=pcf8574\n'
                     'THREE_MM_CHARACTER_DISPLAY_APPROVED_PROFILE='+'a'*64+'\n'
                     'THREE_MM_CHARACTER_DISPLAY_PRIVATE_KEY=private\n')
    destination=tmp_path/'agent.env'
    start=SCRIPT.index('# Only Agent configuration enters its own environment;')
    source=SCRIPT[start:SCRIPT.index('PYTHONPATH=',start)]
    result=run(f'environment_file={original}\nagent_environment_file={destination}\n'+"""
install() {
  if [[ $1 == -d ]]; then return; fi
  cp "${@: -2:1}" "${@: -1}"
}
"""+source)
    assert result.returncode==0,result.stderr
    saved=destination.read_text()
    assert 'THREE_MM_AGENT_ROLE=node' in saved and 'THREE_MM_GPIO_INPUTS=1,2' in saved
    assert 'THREE_MM_CORE_URL=https://hub.example' in saved and 'THREE_MM_PROVISIONING_DATA_DIR=/state' in saved
    assert all(key not in saved for key in ('DATABASE_URL','AI_SETTINGS_MASTER_KEY','JWT_SECRET'))
    assert 'THREE_MM_CHARACTER_DISPLAY_DRIVER' not in saved
    assert 'THREE_MM_CHARACTER_DISPLAY_APPROVED_PROFILE' not in saved
    assert 'THREE_MM_CHARACTER_DISPLAY_PRIVATE_KEY' not in saved


@pytest.mark.parametrize('master_key', ['', 'environment-only-test-key'])
def test_runtime_activation_gets_local_identity_key_without_argument_disclosure(tmp_path, master_key):
    launcher = tmp_path / 'components/system_runtime/activate.py'
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    result = run(
        'release_python() { printf checked_python; }\n'
        'verify_runtime() { :; }\n'
        f'expected_key={shlex.quote(master_key)}\n'
        + (f'ai_master_key={shlex.quote(master_key)}\n' if master_key else '')
        + """
checked_python() {
  if [[ $* != *--check-active* ]]; then
    [[ ${AI_SETTINGS_MASTER_KEY-} == "$expected_key" ]] || return 1
    if [[ -n $expected_key ]]; then [[ $* != *"$expected_key"* ]] || return 1; fi
  fi
}
"""
        + section('activate_runtime() {', 'restore_runtime_units() {')
        + f'\nactivate_runtime {shlex.quote(tmp_path.as_posix())}\n'
    )
    assert result.returncode == 0, result.stderr
