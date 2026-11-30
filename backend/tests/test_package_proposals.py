import asyncio
import base64
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.artifacts import review_sources as r, offer_delivery as delivery, api as artifact_api
from backend.db.module import ModulePackage
from backend.tests.test_module_inspection import api
from backend.tests.test_module_packages import application_package
from backend.tests.test_module_packages import manifest, package


@pytest.fixture
def offer(tmp_path, monkeypatch):
    data = application_package()
    item = dict(module_id='org.3mm.workflow-reference', version='1.0.0',
                sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
    token = 'a'*64
    pin = dict(module_id='org.example.producer', recipient='target', instance_id='example', artifact_sha256='b'*64)
    policy = {'sources': {'pilot': {'origin':'https://source.test','token':token}},
              'recipients': {hashlib.sha256(token.encode()).hexdigest():pin}}
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(policy))
    monkeypatch.setenv('THREE_MM_PACKAGE_REVIEW_CONFIG', str(path))
    return item, data, path, policy


url = '/api/v1/modules/proposal-sources/pilot/job-42/inspect'
register = url.replace('/inspect', '/register')


@pytest.mark.parametrize('scenario', ['add_twice', 'withdrawn', 'changed_metadata', 'changed_zip',
                                      'different_offer', 'expired', 'source_rotated', 'actor', 'no_review', 'collision'])
def test_registers_only_current_admins_exact_review_without_lifecycle(api, offer, monkeypatch, scenario):
    from backend.db.module import ApplicationExtensionInstallation, ModuleInstallation
    from backend.db.user import User
    item, blob, path, policy = offer
    uploads = path.parent / 'uploads'
    monkeypatch.setattr(artifact_api, 'get_settings', lambda: SimpleNamespace(backend=SimpleNamespace(uploads_dir=uploads)))
    monkeypatch.setattr(artifact_api, 'compile_ui_package', lambda *_: pytest.fail('Registration compiled an interface'))
    phase, reads = 'review', []
    async def fetch(source, ref, mime, limit):
        reads.append(mime)
        if mime == 'application/zip':
            return blob + b'!' if phase == 'register' and scenario == 'changed_zip' else blob
        if phase == 'register':
            if scenario == 'withdrawn' and len(reads) == 3:
                raise r.refused(403, 'Recipient access withdrawn')
            if scenario == 'changed_metadata':
                return json.dumps(dict(item, version='3.0.0')).encode()
        return json.dumps(item).encode()
    monkeypatch.setattr(r, 'fetch', fetch)
    headers = {'Authorization':api.headers()['Authorization']}
    def post(endpoint, body, hdr=headers):
        return api.client.post(endpoint, json=body, headers=hdr)
    assert post(register, {'selected':item}, {}).status_code == 401
    assert post(register, {'selected':item}, {'Authorization':api.headers(2)['Authorization']}).status_code == 403
    review = post(url, item)
    assert review.status_code == 200, review.text
    token = review.headers['x-3mm-package-review']
    body = {'selected':item, 'review_receipt':token}
    phase = 'register'; reads.clear()
    endpoint = register
    if scenario == 'different_offer': endpoint = register.replace('job-42', 'other-offer')
    if scenario == 'expired':
        monkeypatch.setattr(r, 'time', SimpleNamespace(time=lambda: int(token.split('.')[0])+1))
    if scenario == 'source_rotated':
        policy['sources']['pilot']['token']='c'*64; path.write_text(json.dumps(policy))
    if scenario == 'actor':
        api.db.get(User,1).role='user';api.db.commit()
    if scenario == 'no_review': body.pop('review_receipt')
    if scenario == 'collision':
        api.db.add(ModulePackage(**dict(item,sha256='d'*64),manifest={},file_path='unrelated',registrations=[]))
        api.db.commit()
    response = post(endpoint,body)
    if scenario == 'add_twice':
        assert response.status_code == 200 and response.json()==item, response.text
        assert post(endpoint,body).json()==item
        assert post(url,item).json()['catalog']['status']=='exact_artifact'
        assert len(list(api.db.scalars(select(ModulePackage))))==1
        assert (uploads/'modules'/(item['sha256']+'.zip')).read_bytes()==blob
    else:
        assert response.status_code=={'withdrawn':403,'actor':403,'no_review':422}.get(scenario,409), response.text
        if scenario in ('expired','different_offer','actor','source_rotated','no_review'): assert not reads
        assert not uploads.exists()
        assert api.db.scalar(select(ModulePackage).where(ModulePackage.sha256==item['sha256'])) is None
    assert api.db.scalar(select(ApplicationExtensionInstallation)) is None
    assert api.db.scalar(select(ModuleInstallation)) is None


def test_deferred_ui_build_is_separate_and_authenticates_exact_package(api, offer, monkeypatch):
    from pathlib import Path
    from backend.applications.management import api as apps
    from backend.db.module import ApplicationExtensionInstallation
    item, blob, path, _ = offer
    monkeypatch.setenv('COMPILED_UI_ARTIFACTS_DIR', str(path.parent/'builds'))
    target = path.parent/'uploads'
    monkeypatch.setattr(artifact_api, 'get_settings', lambda: SimpleNamespace(backend=SimpleNamespace(uploads_dir=target)))
    async def fetch(source, ref, mime, limit):
        return json.dumps(item).encode() if mime=='application/json' else blob
    monkeypatch.setattr(r,'fetch',fetch)
    api.app.include_router(apps.router)
    headers={'Authorization':api.headers()['Authorization']}
    ticket=api.client.post(url,json=item,headers=headers).headers['x-3mm-package-review']
    assert api.client.post(register,json={'selected':item,'review_receipt':ticket},headers=headers).status_code==200
    base='/api/v1/application-extensions/packages/'+item['sha256']
    assert api.client.get(base+'/configuration',headers=headers).json()['ui_preparation_required'] is True
    compiled=[]
    def build(data, validated):
        assert data==blob and validated.sha256==item['sha256']
        compiled.append(validated.sha256)
        (path.parent/'builds'/item['module_id']/item['version']/item['sha256']).mkdir(parents=True)
    monkeypatch.setattr(apps.compiled_ui,'compile_ui_package',build)
    assert api.client.post(base+'/prepare-ui').status_code==401
    assert api.client.post(base+'/prepare-ui',headers=api.headers(2)).status_code==403
    assert not compiled
    assert api.client.post(base+'/prepare-ui',headers=headers).json()=={'sha256':item['sha256']}
    assert api.client.get(base+'/configuration',headers=headers).json()['ui_preparation_required'] is False
    row=api.db.scalar(select(ModulePackage));Path(row.file_path).write_bytes(blob+b'!')
    assert api.client.post(base+'/prepare-ui',headers=headers).status_code==422
    assert compiled==[item['sha256']] and api.db.scalar(select(ApplicationExtensionInstallation)) is None


def test_same_inspection_contract_for_non_application(api, offer, monkeypatch):
    blob=package(manifest(compatibility={'protocol':'1.0','architectures':['any']}))
    item=dict(module_id='org.3mm.demo',version='1.0.0',size_bytes=len(blob),sha256=hashlib.sha256(blob).hexdigest())
    async def fetch(source,ref,mime,limit):
        return json.dumps(item).encode() if mime=='application/json' else blob
    monkeypatch.setattr(r,'fetch',fetch)
    direct=api.client.post('/api/v1/modules/packages/inspect?include_authority_review=true',content=blob,headers=api.headers())
    proposed=api.client.post(url,json=item,headers={'Authorization':api.headers()['Authorization']})
    assert direct.status_code==proposed.status_code==200
    assert direct.json()==proposed.json()


@pytest.mark.parametrize('revoked',['source','actor'])
def test_authority_rechecked_before_return(api, offer, monkeypatch, revoked):
    from backend.db.user import User
    item,data,path,policy=offer
    calls=[]
    async def fetch(source,ref,mime,limit):
        calls.append(mime)
        if len(calls)==3:
            if revoked=='source':
                policy['sources']['pilot']['token']='c'*64
                path.write_text(json.dumps(policy))
            else:
                admin=api.db.get(User,1);admin.is_blocked=True;api.db.commit()
        return json.dumps(item).encode() if mime=='application/json' else data
    monkeypatch.setattr(r,'fetch',fetch)
    reply=api.client.post(url,json=item,headers={'Authorization':api.headers()['Authorization']})
    assert reply.status_code==(409 if revoked=='source' else 401)
    assert 'manifest' not in reply.json() and api.db.scalar(select(ModulePackage)) is None


def test_receiving_and_rechecking(api, offer, monkeypatch):
    item, data, _, _ = offer
    calls = []
    async def fetch(source, ref, mime, limit):
        assert ref == 'job-42'
        calls.append(mime)
        return json.dumps(item).encode() if mime == 'application/json' else data
    monkeypatch.setattr(r, 'fetch', fetch)
    client = api.client
    def inspect(payload=item, user=1):
        return client.post(url, json=payload, headers={'Authorization':api.headers(user)['Authorization']})
    assert client.post(url, json=item).status_code == 401
    assert inspect(user=2).status_code == 403
    assert inspect(user=3).status_code == 401
    assert inspect(dict(item,url='https://elsewhere.test')).status_code == 422
    assert calls == []
    result = client.get('/api/v1/modules/proposal-sources/pilot',headers=api.headers()).json()
    assert result == {'proposal_version':1,'source':'pilot'}
    assert inspect(dict(item,version='2.0.0')).status_code == 409
    calls.clear()
    for _ in range(2):
        reply = inspect()
        assert reply.status_code == 200, reply.text
        assert reply.json()['sha256'] == item['sha256'] and reply.json()['catalog']['status'] == 'new'
        assert reply.headers['cache-control'] == 'no-store'
    assert calls == ['application/json','application/zip','application/json']*2
    item['version'] = '7.0.0'
    assert inspect().status_code == 409
    assert api.db.scalar(select(ModulePackage)) is None


@pytest.mark.parametrize('cached',[False,True])
def test_withdrawal_even_if_cached(api, offer, monkeypatch, cached):
    item,data,path,_ = offer
    if cached:
        directory=path.parent/'uploads'/'modules';directory.mkdir(parents=True)
        local=directory/(item['sha256']+'.zip');local.write_bytes(data)
        monkeypatch.setattr(artifact_api,'get_settings',lambda:SimpleNamespace(backend=SimpleNamespace(uploads_dir=directory.parent)))
        api.db.add(ModulePackage(**item,manifest={},file_path=str(local),registrations=[]));api.db.commit()
    reads=[]
    async def fetch(source,ref,mime,limit):
        if mime == 'application/zip':
            assert not cached
            return data
        reads.append(1)
        if len(reads)==2:raise r.refused(403,'Withdrawn')
        return json.dumps(item).encode()
    monkeypatch.setattr(r,'fetch',fetch)
    reply=api.client.post(url,json=item,headers={'Authorization':api.headers()['Authorization']})
    assert reply.status_code==403 and 'manifest' not in reply.json()
    assert len(reads)==2


def test_source_pin_scope_and_chunks(offer,monkeypatch):
    item,data,path,policy=offer
    active=SimpleNamespace(instance_id='example',enabled=True,status='active',authority_mode='enforced')
    pkg=SimpleNamespace(sha256='b'*64)
    op=SimpleNamespace(kind='query',audiences=['internal'],required_permission=None)
    async def invoke(db,module,operation,req,audience,*,offer_guard):
        assert (module,operation,audience)==('org.example.producer','package_offer_read','internal')
        offer_guard(active,pkg,op)
        p=req.payload
        assert p['recipient']=='target'
        if p['offer_id']!='job-42':return {'available':False}
        return {'identity':item, 'data':base64.b64encode(data[p['offset']:p['offset']+p['limit']]).decode()}
    monkeypatch.setattr(delivery,'_invoke_http',invoke)
    app=FastAPI();app.include_router(delivery.router);app.dependency_overrides[delivery.get_db]=lambda:None
    with TestClient(app,base_url='https://source.test') as client:
        pathurl=r.OFFER_PATH+'job-42'
        hdr={'Authorization':'Bearer '+'a'*64, 'Accept':'application/zip'}
        assert client.get(pathurl).status_code==403
        assert client.get('http://source.test'+pathurl,headers=hdr).status_code==403
        assert client.get(pathurl,headers={**hdr,'Accept':'*/*'}).status_code==406
        assert client.get(r.OFFER_PATH+'someone-else',headers=hdr).status_code==404
        assert client.get(pathurl,headers=hdr).content==data
        assert client.get(pathurl,headers={**hdr,'Accept':'application/json'}).json()==item
        for obj,key,new in [(active,'enabled',False),(active,'authority_mode','review_required'),(active,'instance_id','another'),(op,'kind','command'),(op,'audiences',['public']),(op,'required_permission','staff'),(pkg,'sha256','c'*64)]:
            original=getattr(obj,key);setattr(obj,key,new)
            assert client.get(pathurl,headers=hdr).status_code==403
            setattr(obj,key,original)
        policy['recipients'].clear();path.write_text(json.dumps(policy))
        assert client.get(pathurl,headers=hdr).status_code==403


@pytest.mark.parametrize('case',['redirect','encoded','oversize','interrupted','denied'])
def test_transport_not_allowed_to_redirect_or_leak(monkeypatch,case):
    contacted=[]
    def handler(req):
        contacted.append(str(req.url))
        if case=='interrupted':raise httpx.ReadError('interrupted')
        if case=='denied':return httpx.Response(403)
        if case=='redirect':return httpx.Response(302,headers={'location':'https://other.test'})
        headers={'content-type':'application/zip'}
        if case=='encoded':headers['content-encoding']='gzip'
        return httpx.Response(200,headers=headers,stream=httpx.ByteStream(b'x'*16))
    original=httpx.AsyncClient
    def client(**kw):
        assert kw['trust_env'] is False and kw['follow_redirects'] is False
        return original(**kw,transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx,'AsyncClient',client)
    with pytest.raises(r.HTTPException) as refusal:
        asyncio.run(r.fetch(r.Source(origin='https://source.test',token='a'*64),'offer','application/zip',10))
    assert refusal.value.status_code in (403,409,502) and contacted==['https://source.test'+r.OFFER_PATH+'offer']
