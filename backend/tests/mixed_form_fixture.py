"""Build a neutral mixed package for admission/HTTP tests. No dependency on a product app."""
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

from tools.application_project import write_member
from tools.build_public_form_reference import build_package, object_schema


def build_mail_form(change=None):
    def declare(manifest, app, ui):
        manifest['permissions'] += ['network.outbound', 'secrets.use']
        manifest['configuration_schema']['properties'].update(
            MAIL_SERVER={'type': 'string'}, MAIL_KEY={'type': 'string', 'x-3mm-secret-reference': True})
        app.update(optional_resources=['connector:notify'], connectors=[dict(
            connector_id='notify', authentication='smtp', allowed_schemes=['smtp+starttls', 'smtps'],
            destination_config_key='MAIL_SERVER', credential_ref_config_key='MAIL_KEY',
            path_prefix='/send', supports_mutations=True)])
        if change:
            change(manifest, app, ui)
    return build_staff_files(declare)


def build_staff_files(change=None):
    def declare(manifest, app, ui):
        app['permissions'].append(dict(permission_id='edit_files', label={'en':'Edit files'}, description={'en':'Change private files'}))
        app['storage']['private_files'] = dict(file_contract_version=2, mode='read_write', max_file_bytes=65536,
            max_total_bytes=131072, max_files=4, max_uploads=2, max_staging_bytes=131072, upload_ttl_seconds=300,
            public_links=False, media_transforms=False)
        app['routes'][0]['private_files'] = dict(contract_version=1, read_permission='use_desk', write_permission='edit_files')
        if change:
            change(manifest, app, ui)
    return build_mixed(declare)


def build_mixed(change=None):
    def pack(items):
        out = io.BytesIO()
        with ZipFile(out, 'w') as archive:
            for name, value in items.items():
                write_member(archive, name, value if isinstance(value, bytes) else json.dumps(value).encode())
        return out.getvalue()

    with ZipFile(io.BytesIO(build_package(guest=True))) as z:
        manifest, app = (json.loads(z.read(n)) for n in ('manifest.json', 'application-extension.json'))
        artifact = app['service']['artifact']
        with ZipFile(io.BytesIO(z.read(artifact))) as whl:
            files = {n: whl.read(n) for n in whl.namelist()}
    files['public_guest_reference/service.py'] = (Path(__file__).parent/'fixtures/mixed_form_service.py').read_bytes()
    wheel = pack(files)
    app['service']['artifact_sha256'] = hashlib.sha256(wheel).hexdigest()
    manifest['runtimes'].append('ui')
    manifest['entrypoints']['ui'] = 'compiled-ui.json'
    contract = object_schema(slot={'type':'string','maxLength':16}, day={'type':'string','maxLength':10})
    app['operations'][2]['input_schema'] = contract
    app['permissions'] = [{'permission_id':'use_desk','label':{'en':'Desk'},'description':{'en':'Operate the private desk'}}]
    app['routes'] = [{'route_id':'desk','entrypoint_id':'desk','audience':'operator','required_permissions':['use_desk']}]
    for op in ('claim_slot','inspect_slot','release_slot'):
        read = op == 'inspect_slot'
        app['operations'].append(dict(operation_id=op, kind='query' if read else 'command', audiences=['operator'],
            idempotency='forbidden' if read else 'required', required_permission='use_desk', input_schema=contract,
            output_schema=app['operations'][2]['output_schema'] if op=='claim_slot' else object_schema(occupied={'type':'boolean'})))
    ui = dict(compiled_ui_version=1,module_id=manifest['module_id'],version=manifest['version'],
        entrypoints=[dict(entrypoint_id='desk',kind='route',source='source/frontend/Desk.vue',route='/desk',label={'en':'Desk'})])
    if change:
        change(manifest, app, ui)
    component = b'''<script setup>
import {onMounted, ref} from 'vue'
import {useApplicationHost} from '@platform/application-ui/v1'
const host=useApplicationHost(), result=ref(null)
onMounted(async()=>{result.value=await host.invoke('inspect_slot',{slot:'A',day:'2030-07-14'})})
</script><template><p>{{ result===null ? 'Loading' : result.occupied ? 'Occupied' : 'Free' }}</p></template>'''
    return pack({'manifest.json':manifest,'application-extension.json':app,'compiled-ui.json':ui,
                 'source/frontend/Desk.vue':component,artifact:wheel})
