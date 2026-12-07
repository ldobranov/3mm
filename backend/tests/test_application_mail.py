"""CAP12: reviewed notification, not a general mail relay."""
import json
import socket
import smtplib
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from backend.applications.connectors.broker import (
    ApplicationConnectorError, _mail_message, prepare_connector_request,
    record_connector_outcome, validate_destination_origin,
)
from backend.applications.connectors.secrets import ApplicationSecretError, validate_credential
from backend.applications.management import connector_settings as settings
from backend.applications.authority.management import AuthorityManagementError
from backend.artifacts.packages import ModulePackageError, validate_module_package
from backend.db.module import ApplicationExtensionInstallation
from backend.tests.mixed_form_fixture import build_mail_form
from backend.tests.test_application_consent import allow, preview
from backend.tests.test_application_public_forms import (
    LINUX_LAB, _http, form_stack, installed, source_installed, source_subject,
)
from components.platform_runtime.connector_execute import execute

ORIGIN = 'smtp+starttls://mail.example.test:587'
ACCOUNT = dict(username='sender@example.test', password='not-a-real-password', recipient='ops@example.test')
MESSAGE = dict(subject='Потвърждение', text='Ред едно\nРед две')


@pytest.mark.parametrize('scheme', ['smtps', 'smtp+starttls'])
def test_real_tls_submission_to_loopback_only(tmp_path, monkeypatch, scheme):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from ipaddress import ip_address

    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'loopback')])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address('127.0.0.1'))]), critical=False)
            .sign(key, hashes.SHA256()))
    ca, private = tmp_path/'ca.pem', tmp_path/'key.pem'
    ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(ca, private)
    trusted = ssl.create_default_context(cafile=str(ca))
    monkeypatch.setattr(ssl, 'create_default_context', lambda: trusted)

    def server():
        with listener.accept()[0] as sock:
            sock.settimeout(5)
            if scheme == 'smtp+starttls':
                with sock.makefile('rb') as raw:
                    sock.sendall(b'220 test\r\n')
                    assert raw.readline().lower().startswith(b'ehlo ')
                    sock.sendall(b'250-test\r\n250 STARTTLS\r\n')
                    assert raw.readline() == b'STARTTLS\r\n'
                    sock.sendall(b'220 ready\r\n')
            with tls.wrap_socket(sock, server_side=True) as secure, secure.makefile('rb') as stream:
                if scheme == 'smtps':
                    secure.sendall(b'220 test\r\n')
                assert stream.readline().lower().startswith(b'ehlo ')
                secure.sendall(b'250-test\r\n250 AUTH PLAIN\r\n')
                assert stream.readline().startswith(b'AUTH PLAIN ')
                secure.sendall(b'235 ok\r\n')
                for expected in (b'mail from:<sender@example.test>', b'rcpt to:<ops@example.test>'):
                    assert stream.readline().strip().lower() == expected
                    secure.sendall(b'250 ok\r\n')
                assert stream.readline().strip().lower() == b'data'
                secure.sendall(b'354 send\r\n')
                lines = []
                while (line := stream.readline()) != b'.\r\n':
                    assert line
                    lines.append(line)
                secure.sendall(b'250 accepted\r\n')
                return BytesParser(policy=policy.default).parsebytes(b''.join(lines))

    with socket.create_server(('127.0.0.1', 0)) as listener, ThreadPoolExecutor(1) as pool:
        listener.settimeout(6)
        future = pool.submit(server)
        origin = f'{scheme}://127.0.0.1:{listener.getsockname()[1]}'
        result = execute(dict(method='POST', smtp=dict(ACCOUNT, **MESSAGE, origin=origin), timeout_seconds=5))
        delivered = future.result(timeout=7)
    assert result['outcome'] == 'succeeded' and result['http_status'] is None
    assert delivered['Subject'] == MESSAGE['subject'] and delivered['To'] == ACCOUNT['recipient']
    assert delivered.get_content().splitlines() == MESSAGE['text'].splitlines()


@pytest.mark.parametrize('stage,category,outcome', [
    ('tls', 'smtp_tls', 'failed'), ('auth', 'smtp_auth', 'rejected'), ('lost', 'connection_lost', 'ambiguous'),
])
def test_no_plaintext_fallback_no_server_details_and_no_replay(monkeypatch, stage, category, outcome):
    sends = []

    class RefusingServer:
        def starttls(self, *, context):
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
            if stage == 'tls':
                raise smtplib.SMTPNotSupportedError('private')

        def login(self, *_):
            assert stage != 'tls'
            if stage == 'auth':
                raise smtplib.SMTPAuthenticationError(535, b'private')

        def send_message(self, *args, **kwargs):
            sends.append(1)
            raise smtplib.SMTPServerDisconnected('private')

        def close(self):
            pass

    monkeypatch.setattr(smtplib, 'SMTP', lambda *a, **kw: RefusingServer())
    result = execute(dict(method='POST', smtp=dict(ACCOUNT, **MESSAGE, origin=ORIGIN), timeout_seconds=3))
    assert (result['error_category'], result['outcome']) == (category, outcome)
    assert 'private' not in str(result) and len(sends) == int(stage == 'lost')


def test_mixed_admission_excludes_arbitrary_network_and_implicit_grants():
    assert validate_module_package(build_mail_form()).application_extension.connectors[0].authentication == 'smtp'
    for change in (
        lambda m, a, ui: a.update(optional_resources=[]),
        lambda m, a, ui: a['connectors'][0].update(allowed_schemes=['http', 'smtps']),
        lambda m, a, ui: a['connectors'][0].update(allowed_schemes=['https'], authentication='basic'),
        lambda m, a, ui: a['connectors'][0].update(path_prefix='/'),
        lambda m, a, ui: m['configuration_schema'].update(required=['MAIL_SERVER']),
        lambda m, a, ui: m['configuration_schema']['properties']['MAIL_SERVER'].update(default=ORIGIN),
        lambda m, a, ui: m.update(configuration_defaults={'MAIL_SERVER': ORIGIN}),
    ):
        with pytest.raises(ModulePackageError):
            validate_module_package(build_mail_form(change))


@pytest.mark.parametrize('value', ['smtp://mail.example.test:25', ORIGIN+'/other',
                                   'smtps://user@host:465', 'smtps://host', 'smtps://host:0'])
def test_mail_origin(value):
    with pytest.raises(ApplicationConnectorError):
        validate_destination_origin(value, ('smtps', 'smtp+starttls'))


def test_no_envelope_override_or_injection():
    for value in [dict(MESSAGE, to='other@example.test'), dict(MESSAGE, subject='a\r\nBcc: me'),
                  dict(MESSAGE, text='x'*16385), dict(MESSAGE, text=''), dict(MESSAGE, subject=3)]:
        with pytest.raises(ApplicationConnectorError):
            _mail_message(json.dumps(value).encode())
    for recipient in ['bad', 'a@b.test,c@d.test', 'a@b.test\nBcc: c@d.test']:
        with pytest.raises(ApplicationSecretError):
            validate_credential('smtp', dict(ACCOUNT, origin=ORIGIN, recipient=recipient))


@LINUX_LAB
@pytest.mark.parametrize('form_stack', ['mail'], indirect=True)
def test_mixed_mail_requires_separate_live_grant_and_one_receipt(form_stack):
    from backend.db.module import ApplicationConnectorAttempt

    s = form_stack
    review = preview(s)
    assert 'connector:notify' not in review['scopes']
    assert allow(s, review, enable_public_form=True)['effective']
    sha = s.ui_build.source_sha256

    def configure(**values):
        state = settings.inspect(s.manager, sha, s.token)
        change = settings.ConnectorSettingsRequest(
            request_id=uuid4().hex, expected_snapshot=state['snapshot'], **values)
        return settings.configure(s.manager, sha, 'notify', change, s.token)

    result = configure(action='save', destination_origin=ORIGIN, create_credential=True,
                       credential_label='Alerts', credential=ACCOUNT)
    secret = result['state']['credential']['secret_ref']
    with pytest.raises(AuthorityManagementError):
        configure(action='save', destination_origin='smtps://elsewhere.test:465', secret_ref=secret)
    review = preview(s)
    assert 'connector:notify' in review['scopes'] and 'connector:notify' not in review['selected_scopes']
    for value in ACCOUNT.values():
        assert value not in json.dumps([result, review, settings.inspect(s.manager, sha, s.token)])
    assert allow(s, review, enable_public_form=True)['effective']
    assert _http(s, path='/demo-guest', headers={})[0] == 200

    def send(db, key, **changes):
        fields = dict(connector_id='notify', request_id=key, method='POST', path='/send',
                      headers={}, body=json.dumps(MESSAGE).encode(), idempotency_key=key)
        return prepare_connector_request(db, db.get(ApplicationExtensionInstallation, 1), **{**fields, **changes})

    key = 'connector_' + uuid4().hex
    with Session(s.engine) as db, pytest.raises(ApplicationConnectorError):
        send(db, key)
    assert allow(s, preview(s), scopes=['connector:notify'], enable_public_form=True)['effective']
    for changes in [dict(path='/send/other'), dict(method='GET'), dict(headers={'Accept':'text/plain'}),
                    dict(idempotency_key='different'), dict(body=b'{"subject":"hello","text":"a","to":"x"}')]:
        with Session(s.engine) as db, pytest.raises(ApplicationConnectorError):
            send(db, key, **changes)
    with Session(s.engine) as db:
        plan = send(db, key)
        assert plan['smtp'] == dict(ACCOUNT, **MESSAGE, origin=ORIGIN)
        assert send(db, key)['duplicate']
        record_connector_outcome(db, db.get(ApplicationConnectorAttempt, plan['attempt_id']),
            dict(outcome='ambiguous', error_category='connection_lost', http_status=None))
        assert send(db, key)['outcome'] == 'ambiguous'
    configure(action='revoke', secret_ref=secret, confirm_credential_change=True)
    with Session(s.engine) as db, pytest.raises(ApplicationConnectorError):
        send(db, 'connector_' + uuid4().hex)
