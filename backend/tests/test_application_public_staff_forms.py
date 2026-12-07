"""CAP10: one packaged native service, separate guest/authorized staff ingress."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.cookiejar import CookieJar
import os
import re
import select
import socket
import sqlite3
from threading import Barrier
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPCookieProcessor
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.applications.management import access_api, api
from backend.artifacts.packages import ModulePackageError, validate_module_package
from backend.config import ApplicationRuntimeSettings
from backend.storage.sessions import get_db
from backend.tests.mixed_form_fixture import build_mixed
from backend.tests.mixed_form_fixture import build_staff_files
from backend.tests.test_application_public_forms import (
    LINUX_LAB, _http, form_stack, installed, source_installed, source_subject,
)


@pytest.mark.parametrize('change', [
    lambda m,a,u: a['routes'][0].update(audience='public', required_permissions=[]),
    lambda m,a,u: a['operations'][-1].update(audiences=['public'], required_permission=None),
    lambda m,a,u: m.update(capabilities={'consumes':['gpio.digital.control']}),
])
def test_no_extra_anonymous_or_resource_surface(change):
    assert validate_module_package(build_mixed()).compiled_ui
    with pytest.raises(ModulePackageError):
        validate_module_package(build_mixed(change))


@pytest.mark.parametrize('change', [
    lambda m,a,u: a['storage']['private_files'].update(public_links=True),
    lambda m,a,u: a['routes'][0].pop('private_files'),
    lambda m,a,u: a['routes'][0]['private_files'].pop('write_permission'),
    lambda m,a,u: a['routes'][0].update(audience='public', required_permissions=[]),
    lambda m,a,u: a['routes'][0]['private_files'].update(read_permission='unknown'),
])
def test_mixed_files_require_exact_private_staff_declarations(change):
    assert validate_module_package(build_staff_files()).application_extension.storage.private_files
    with pytest.raises(ModulePackageError):
        validate_module_package(build_staff_files(change))


class Visitor:
    def __init__(self, stack):
        self.stack = stack
        self.cookies = CookieJar()
        self.open = build_opener(HTTPCookieProcessor(self.cookies)).open

    def http(self, fields=None):
        status, _, text = _http(self.stack, path='/demo-guest', fields=fields, headers={}, open_request=self.open)
        return status, text

    def fields(self, pair):
        status, html = self.http()
        assert status == 200
        proof = dict(re.findall(r'name="(_guest_id|_request_id)" value="([0-9a-f]{32})"', html))
        assert set(proof) == {'_guest_id', '_request_id'}
        return {**proof, **pair}

    def abandon_response(self, fields):
        origin = self.stack.form_url
        target = urlsplit(origin)
        cookie = '; '.join(x.name+'='+x.value for x in self.cookies)
        body = urlencode(fields).encode()
        request = (f'POST /demo-guest HTTP/1.1\r\nHost: {target.netloc}\r\nOrigin: {origin}\r\n'
                   f'Content-Type: application/x-www-form-urlencoded\r\nCookie: {cookie}\r\n'
                   f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n').encode()+body
        with socket.create_connection((target.hostname,target.port), timeout=7) as conn:
            conn.sendall(request)
            assert select.select([conn], [], [], 7)[0]  # Close without reading status, headers or body.


@pytest.fixture
def staff(form_stack, monkeypatch):
    import pwd
    from backend.tests.test_application_response_relay import relay

    s = form_stack
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(access_api.router)
    def db():
        with Session(s.engine) as session:
            yield session
    app.dependency_overrides[get_db] = db
    with relay(s.form_keys.parent) as responses, TestClient(app) as client:
        settings = ApplicationRuntimeSettings(key_root=s.form_keys, application_response_socket=responses.path,
                                             runtime_user=pwd.getpwuid(os.geteuid()).pw_name)
        monkeypatch.setattr(api, 'get_settings', lambda: SimpleNamespace(applications=settings))
        def invoke(op, pair, token=None):
            context = dict(host_version=1, entrypoint_id='desk', artifact_sha256=s.ui_build.source_sha256,
                           built_ui_sha256=s.ui_build.built_ui_sha256)
            data = {'payload':pair, 'ui_context':context}
            if op != 'inspect_slot':
                data['idempotency_key'] = uuid4().hex
            return client.post(f'/api/v1/application-extensions/{s.ui_build.module_id}/operator/operations/{op}',
                               json=data, headers={'Authorization':'Bearer '+token} if token else {})
        yield client, invoke


@LINUX_LAB
@pytest.mark.parametrize('form_stack', ['staff-files'], indirect=True)
def test_mixed_file_upload_replace_and_read_are_independent_of_guest_access(form_stack, staff, monkeypatch):
    import hashlib
    from backend.applications.files import api as files
    from backend.applications.files.authority import ApplicationFileAuthorityError, execute_private_file
    from backend.db.module import ApplicationExtensionInstallation
    s = form_stack
    client, _ = staff
    monkeypatch.setattr(files, '_secret', lambda instance: (s.form_keys / (instance+'.key')).read_bytes())
    base = '/api/v1/application-extensions/' + s.ui_build.module_id
    admin = {'Authorization':'Bearer '+s.token}
    viewer = {'Authorization':'Bearer '+s.user_token}
    scopes = ['storage:private_files_read','storage:private_files_write']
    binding = dict(entrypoint_id='desk',artifact_sha256=s.ui_build.source_sha256,built_ui_sha256=s.ui_build.built_ui_sha256)
    query = urlencode(binding)
    visitor = Visitor(s)
    def consent(selected, public, *, first=False):
        r = client.post(base+'/authority/consent/preview',headers=admin,json={'request_id':uuid4().hex})
        assert r.status_code == 200,r.text
        review = r.json()
        assert sorted(review['scopes']) == scopes
        if first:
            assert review['selected_scopes']==[] and not review['public_form']['enabled']
        r = client.post(base+'/authority/consent/allow',headers=admin,json=dict(request_id=uuid4().hex,preview_id=review['preview_id'],
            expected_revision=review['revision'],fingerprint=review['fingerprint'],scopes=selected,
            user_permissions=['use_desk','edit_files'],accept_native_code=True,enable_public_form=public))
        assert r.status_code == 200,r.text
    def control(who, op, **fields):
        return client.post(base+'/files/control',headers=who,json={'ui_context':{'host_version':1,**binding},
            'file_request':dict(file_request_version=2,request_id=uuid4().hex,operation=op,**fields)})
    def begin(who, data, old=None):
        return control(who,'begin',file_id='map',filename='map.png',content_type='image/png',size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),expected_sha256=old)
    def save(data, old=None):
        r=begin(admin,data,old); assert r.status_code==200,r.text
        uid=r.json()['upload_id']
        r=client.post(base+'/files/uploads/'+uid+'/chunks?'+query+'&offset=0',headers={**admin,'Content-Type':'application/octet-stream'},content=data)
        assert r.status_code==200,r.text
        r=control(admin,'finalize',upload_id=uid);assert r.status_code==200,r.text
        return r.json()['file']['sha256']
    content=base+'/files/map/content?'+query
    consent([],True,first=True)
    assert visitor.http()[0]==200 and begin(admin,b'one').status_code==403
    consent(scopes,False)
    assert visitor.http()[0]==503
    assert client.post(base+'/permissions/grants',headers=admin,json={'user_id':2,'permission_id':'use_desk'}).status_code==201
    old=save(b'first private image'); save(b'replacement',old)
    assert begin(viewer,b'new').status_code==403
    assert client.get(content,headers=viewer).content==b'replacement'
    consent(scopes,True)
    assert visitor.http()[0]==200
    assert control(viewer,'stat',file_id='map').status_code==200
    cookie={'Cookie':'; '.join(c.name+'='+c.value for c in visitor.cookies)}
    for r in (client.get(content,headers=cookie), control(cookie,'stat',file_id='map'),begin(cookie,b'x')):
        assert r.status_code in (401,403),r.text
    assert _http(s,path=base+'/files/map/content',headers=cookie)[0]==404
    # Even the app's signed service identity is not a substitute for the staff session.
    with Session(s.engine) as db, pytest.raises(ApplicationFileAuthorityError):
        execute_private_file(db,db.get(ApplicationExtensionInstallation,1),
            dict(file_request_version=2,request_id=uuid4().hex,operation='stat',file_id='map'),
            transport_secret=(s.form_keys/('a'*24+'.key')).read_bytes())
    consent([],True)
    assert visitor.http()[0]==200 and client.get(content,headers=viewer).status_code==403


@LINUX_LAB
@pytest.mark.parametrize('form_stack', ['mixed'], indirect=True)
def test_concurrent_first_claim_lost_response_and_public_shutdown(form_stack, staff, monkeypatch):
    s = form_stack
    client, invoke = staff
    base = f'/api/v1/application-extensions/{s.ui_build.module_id}'
    admin = {'Authorization': 'Bearer '+s.token}
    operator = {'Authorization': 'Bearer '+s.user_token}
    a, b = ({'slot': slot, 'day':'2030-07-14'} for slot in ('A','B'))
    guest, outsider = Visitor(s), Visitor(s)

    def review():
        response = client.post(base+'/authority/consent/preview', headers=admin, json={'request_id':uuid4().hex})
        assert response.status_code == 200, response.text
        return response.json()

    def access(on=None):
        reviewed = review()
        payload = dict(request_id=uuid4().hex, preview_id=reviewed['preview_id'],
                       expected_revision=reviewed['revision'], fingerprint=reviewed['fingerprint'],
                       scopes=[], user_permissions=[], accept_native_code=True)
        if on is not None:
            payload['enable_public_form'] = on
        assert client.post(base+'/authority/consent/allow', headers=operator, json=payload).status_code == 403
        response = client.post(base+'/authority/consent/allow', headers=admin, json=payload)
        assert response.status_code == 200, response.text
        return response.json()

    def desk(op, pair):
        result = invoke(op, pair, s.user_token)
        assert result.status_code == 200, result.text
        return result.json()

    def rows(pair):
        with closing(sqlite3.connect(s.form_db.as_uri()+'?mode=ro', uri=True)) as db:
            return db.execute('SELECT number,actor,request,active FROM claims WHERE slot=? AND day=?',
                              (pair['slot'], pair['day'])).fetchall()

    assert review()['public_form'] == {'path':'/demo-guest','enabled':False}
    assert access()['effective'] and guest.http()[0] == 503
    assert invoke('inspect_slot', a).status_code in (401,403)
    assert invoke('inspect_slot', a, s.user_token).status_code == 403
    granted = client.post(base+'/permissions/grants', headers=admin, json={'user_id':2, 'permission_id':'use_desk'})
    assert granted.status_code == 201, granted.text
    assert desk('inspect_slot', a) == {'occupied':False}
    assert access(True)['effective'] and review()['public_form']['enabled']
    assert _http(s, path='/desk', headers={})[0] == 404

    fields = guest.fields(a)
    barrier = Barrier(2)
    def go(fn):
        barrier.wait(5)
        return fn()
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(go, lambda: guest.http(fields))
        other = pool.submit(go, lambda: desk('claim_slot', a))
        public, private = first.result(10), other.result(10)['status']
    assert (public, private) in [
        ((200,'Form received.\n'), 'capacity_reached'),
        ((429,'Form is currently not accepting new submissions.\n'), 'accepted'),
    ]
    assert len(rows(a)) == 1 and desk('inspect_slot', a) == {'occupied':True}

    fields = guest.fields(b)
    guest.abandon_response(fields)
    original, = rows(b)
    number, actor, key, active = original
    assert (actor, key, active) == (fields['_guest_id'], fields['_request_id'], 1)
    assert desk('inspect_slot', b) == {'occupied':True}
    assert desk('claim_slot', b) == {'status':'capacity_reached'}
    for _ in range(2):
        assert guest.http(fields) == (200,'Form received.\n')
        assert f'<p>Ref {number}</p>' in guest.http()[1] and rows(b) == [original]
    assert f'<p>Ref {number}</p>' not in outsider.http()[1]
    assert outsider.http(fields)[0] == 403
    assert guest.http({**fields, 'slot':'C'})[0] == 400

    assert access(False)['effective'] and not review()['public_form']['enabled']
    assert guest.http()[0] == guest.http(fields)[0] == 503
    assert rows(b) == [original] and desk('inspect_slot', b) == {'occupied':True}
    assert desk('release_slot', b) == desk('inspect_slot', b) == {'occupied':False}
    assert desk('claim_slot', b)['status'] == 'accepted'
    assert access(True)['effective'] and guest.http(fields)[0] == 403

    # Withdraw only publication after dispatch: a committed write is not a
    # confirmed response, and it must not be automatically repeated.
    from backend.applications.public_web import transport
    late = {'slot':'C', 'day':a['day']}
    fields = guest.fields(late)
    finish = transport.finish_public_http
    def withdraw(*args, **kwargs):
        assert access(False)['effective']
        return finish(*args, **kwargs)
    with monkeypatch.context() as current:
        current.setattr(transport, 'finish_public_http', withdraw)
        code, message = guest.http(fields)
    assert code == 503 and 'not confirmed' in message
    assert len(rows(late)) == 1 and desk('inspect_slot', late) == {'occupied':True}
