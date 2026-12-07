"""Installed-artifact authority over exact administrator-approved native code.

Manual code-review attestations remain a separate local operation. The normal
permission flow records authenticated administrator package consent, without
claiming a manual audit, isolation or publisher provenance.
"""

from contextlib import contextmanager, ExitStack
from backend.applications.authority.tasks import (
    TaskPolicySubjectV11 as PolicySubjectV11, TaskPolicyEvidenceV11 as CorePolicyEvidenceV11,
    TaskReviewContextV11 as AuthorityReviewContextV11, TaskSelectionV11 as AuthoritySelectionV11,
)
from dataclasses import dataclass, field
from backend.applications.authority.composition import (
    QueryPolicySubjectV12 as PolicySubjectV12, QueryPolicyEvidenceV12 as CorePolicyEvidenceV12,
    QueryReviewContextV12 as AuthorityReviewContextV12, QuerySelectionV12 as AuthoritySelectionV12,
)
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.db.application_authority_grant import (
    ApplicationNativeReview as Native, ApplicationAuthorityPlan as Plan,
    ApplicationAuthorityGrant as Grant, ApplicationAuthorityAction as Action,
)
from backend.db.audit_log import AuditLog
from backend.db.authority import CoreAuthorityGuard, new_authority_generation
from backend.db.module import ApplicationExtensionInstallation, ApplicationConnectorBinding
from backend.applications.authority.context import (
    AuthorityReviewContextV1, AuthorityReviewContextV2, AuthoritySelectionV1, AuthoritySelectionV2,
    AuthorityReviewContextV3, AuthoritySelectionV3,
    AuthorityReviewContextV4, AuthoritySelectionV4,
    AuthorityReviewContextV5, AuthoritySelectionV5,
    AuthorityReviewContextV6, AuthoritySelectionV6,
    AuthorityReviewContextV7, AuthoritySelectionV7,
    AuthorityReviewContextV8, AuthoritySelectionV8,
    AuthorityReviewContextV9, AuthoritySelectionV9,
    AuthorityReviewContextV10, AuthoritySelectionV10,
    MAX_INTEGER, _bounded_json, _canonical_bytes, _parse, _parse_versioned, review_authority_context,
    _schema_paths, _subject_schema_paths, _record_schema_paths,
)
from backend.applications.authority.keys import (
    CoreReviewKeyStore, AuthorityReviewKeyError, AuthorityReviewKeyBusy,
)
from backend.system.diagnostics.operations import authority_failure_span
from backend.applications.authority.policy import (
    CorePolicyEvidenceV1, CorePolicyEvidenceV2, PolicySubjectV1, PolicySubjectV2,
    CorePolicyEvidenceV3, PolicySubjectV3,
    CorePolicyEvidenceV4, PolicySubjectV4,
    CorePolicyEvidenceV5, PolicySubjectV5,
    CorePolicyEvidenceV6, PolicySubjectV6,
    CorePolicyEvidenceV7, PolicySubjectV7,
    CorePolicyEvidenceV8, PolicySubjectV8,
    CorePolicyEvidenceV9, PolicySubjectV9,
    CorePolicyEvidenceV10, PolicySubjectV10,
    evaluate_authority_policy, _scopes,
)
from backend.applications.authority.sources import (
    _prepare_installed_package, _read_snapshot, _package_pin, _core_identity, _resolve_code_identity,
    _Unavailable,
)
from backend.applications.authority.subjects import _compose
from backend.applications.authority.policy_reviews import _actor, PolicyReviewStoreError
from backend.applications.authority.metadata import (
    authority_transaction, read_application_authority, read_authority_guard,
)


MAX_CHECKPOINT_ACTIONS_PER_INSTALLATION = 4096
_UI_TRUST_SNAPSHOT = "3mm.current_ui_trust_snapshot"


class AuthorityManagementError(Exception):
    def __init__(self, reason="authority_unavailable"):
        self.reason = reason
        super().__init__("Application authority unavailable: " + reason)


class ConnectorSetupRequired(AuthorityManagementError):
    """Actionable only on an authenticated preview, never an approval."""
    def __init__(self, connector_id, artifact_sha256):
        super().__init__('connector_setup_required')
        self.connector_id = connector_id
        self.artifact_sha256 = artifact_sha256


class AuthorityAdmissionUnavailable(ValueError):
    """No admission decision: a bounded local lock must become available first."""

    def __init__(self, reason):
        if reason not in {'key_busy', 'database_busy'}:
            raise ValueError('Invalid temporary authority admission reason')
        self.reason = reason
        super().__init__('Application authority admission is temporarily unavailable')


def _admission_busy_reason(error):
    if isinstance(error, AuthorityReviewKeyBusy):
        return 'key_busy'
    if isinstance(error, SQLAlchemyError):
        original = getattr(error, 'orig', None)
        code = getattr(original, 'sqlite_errorcode', None)
        if (isinstance(original, sqlite3.OperationalError) and type(code) is int
                and (code & 0xff) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}):
            return 'database_busy'
    return None


def _rollback_before_key_release(db):
    try:
        db.rollback()
    except BaseException:
        # A failed driver rollback must not return a lock-owning connection to
        # the pool, or outlive the key lease. Invalidating closes that connection.
        db.invalidate()
        raise


def _identifier(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise AuthorityManagementError("invalid_request")
    return value


def _digest(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise AuthorityManagementError("invalid_request")
    return value


def _clock():
    # Linux boot time includes suspend; reboot never renews an old review.
    if os.name != "posix" or not hasattr(time, "CLOCK_BOOTTIME"):
        raise AuthorityManagementError("review_clock_unavailable")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f-]{36}", boot):
        raise AuthorityManagementError("review_clock_unavailable")
    return boot, time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1_000_000


def _save(db, key, kind, row, data):
    value = _bounded_json(data, schema_paths=_record_schema_paths(kind, data))
    row.payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    row.key_id, row.seal = key.seal(db, kind, value)
    db.add(row)
    db.flush()
    return value


def _load(db, key, kind, row, record_id):
    return _verified_record(db, key.verify, kind, row, record_id)


def _verified_record(db, verify, kind, row, record_id):
    if row is None:
        raise AuthorityManagementError("record_unavailable")
    # Reuse strict duplicate-key/size handling before authenticating stored JSON.
    from backend.applications.authority.context import _unique_object
    if type(row.payload) is not str or len(row.payload) > 131072:
        raise AuthorityManagementError("record_unavailable")
    value = json.loads(row.payload, object_pairs_hook=_unique_object)
    value = _bounded_json(value, schema_paths=_record_schema_paths(kind, value))
    verify(db, kind, value, row.key_id, row.seal)
    if (set(value) != {"version", "kind", "record_id", "installation_id", "revision", "state", "data"}
            or type(value["version"]) is not int or value["version"] != 1 or value["kind"] != kind
            or value["record_id"] != str(record_id) or value["installation_id"] != row.installation_id):
        raise AuthorityManagementError("record_unavailable")
    _identifier(value["revision"])
    return value


def _envelope(kind, record_id, installation_id, state, data):
    return {"version": 1, "kind": kind, "record_id": str(record_id),
        "installation_id": installation_id, "revision": new_authority_generation(), "state": state, "data": data}


def _native_binding(subject):
    binding = subject.binding
    return {"principal": binding.principal.model_dump(mode="json"),
        "artifact": binding.candidate.model_dump(mode="json"), "recovery_generation": binding.recovery_generation}


def _resource_identity(subject, *, required_only=False):
    value = subject.model_dump(mode="json")
    schema_paths = set(_schema_paths(type(subject), value))
    # Active grant records the reviewed OLD baseline and a separate resulting
    # epoch/revision. Never rewrite the approved review context to fake freshness.
    value["binding"].pop("baseline")
    if required_only and subject.optional_resources:
        # Optional resources cannot withdraw unrelated, required authority.
        # Their exact approved identity is checked separately at every use.
        value.pop('subject_version')
        for name in _resources(subject): value.pop(name, None)
        value['resources'] = {scope: resource.model_dump(mode='json')
            for scope, resource in _subject_scopes(subject).items()
            if scope not in subject.optional_resources}
        schema_paths = {path for path in schema_paths if path[0] not in _resources(subject)}
        for scope, resource in _subject_scopes(subject).items():
            if scope not in subject.optional_resources:
                schema_paths.update(_schema_paths(type(resource), value['resources'][scope], ('resources', scope)))
    return _canonical_bytes(value, schema_paths=schema_paths)


def _resources(subject):
    return {name: getattr(subject, name) for name in ("commands", "connectors", "events", "publications", "private_files", "relational", "checkpoints", "identities", "status_projections", "peer_reads", "sessions", "tasks", "queries")
        if hasattr(subject, name)}


def _subject_scopes(subject):
    return _scopes(**_resources(subject))


def optional_scope_current(subject, grant, scope):
    if scope not in subject.optional_resources: return True
    data = grant['data']['subject']
    approved = _parse(globals()['PolicySubjectV' + str(data['subject_version'])], data)
    old, current = _subject_scopes(approved).get(scope), _subject_scopes(subject).get(scope)
    return old is not None and current is not None and old == current


@dataclass(frozen=True)
class _PreparedAuthority:
    pin: object
    package: object
    built_ui_sha256: str | None = None
    query_providers: dict = field(default_factory=dict)

    def __iter__(self):
        return iter((self.pin, self.package))

    def __getitem__(self, index):
        return (self.pin, self.package)[index]


@dataclass
class _UiTrustSnapshot:
    """Internal, live Session-bound code-trust result, never a cached grant."""

    db: Session
    installation_id: int
    artifact: object
    transaction: object
    active: bool = True
    action_loader: object = None

    def action_for(self, db, request_id):
        self.artifact_for(db, self.installation_id, self.artifact.source_sha256, self.artifact.built_ui_sha256)
        if not callable(self.action_loader):
            raise AuthorityManagementError('record_unavailable')
        value = self.action_loader(request_id)
        if value['installation_id'] != self.installation_id:
            raise AuthorityManagementError('record_unavailable')
        return value

    def artifact_for(self, db, installation_id, source_sha256, expected_build):
        if (not self.active or db is not self.db or self.transaction is None
                or db.get_transaction() is not self.transaction
                or installation_id != self.installation_id
                or source_sha256 != self.artifact.source_sha256
                or expected_build is not None and expected_build != self.artifact.built_ui_sha256):
            raise AuthorityManagementError("artifact_changed")
        return self.artifact


class ApplicationAuthorityManager:
    def recover_local_review_key(self, *, actor_token, expected_key_id, expected_generation):
        """Recover review infrastructure only; do not repair or adopt any old seal."""
        from backend.applications.management.consent import remember_review_choices
        try:
            with self.keys.local_recovery_writer() as replace, Session(self.engine) as db, authority_transaction(db) as mutation:
                actor = _actor(db, actor_token)
                key = replace(db, expected_key_id=expected_key_id, expected_generation=expected_generation,
                    remember_choices=remember_review_choices)
                db.add(AuditLog(user_id=actor[0], action='APPLICATION_AUTHORITY_KEY',
                    entity_type='core_authority', changes={'key_id': key.key_id,
                        'operation': 'recover-key-web', 'permission_approval': 'not_evaluated'}))
                mutation.advance_guard_revision()
        except PolicyReviewStoreError:
            raise AuthorityManagementError('actor_unavailable') from None
        return {'state': 'current', 'permission_approval': 'not_evaluated'}

    def __init__(self, engine, *, uploads_root, core_version, review_key_directory, key_lock_wait_seconds=0):
        self.engine, self.uploads_root, self.core_version = engine, Path(uploads_root), core_version
        self.keys = CoreReviewKeyStore(engine, Path(review_key_directory), lock_wait_seconds=key_lock_wait_seconds)

    def _prepare(self, installation_id, *, include_queries=True):
        try:
            with authority_failure_span('authority.code_prepare'):
                pin, package = _prepare_installed_package(self.engine, installation_id, self.uploads_root, self.core_version)
                build = None
                if package.compiled_ui is not None:
                    from backend.artifacts.compiled_ui import load_compiled_ui_artifact, CompiledUiBuildError
                    try:
                        build = load_compiled_ui_artifact(package).built_ui_sha256
                    except CompiledUiBuildError:
                        pass  # Old/missing/changed outputs cannot acquire scoped UI trust.
                prepared = _PreparedAuthority(pin, package, build)
                if include_queries and package.application_extension.query_dependencies:
                    from backend.applications.authority.composition import prepare_providers
                    return _PreparedAuthority(pin, package, build, prepare_providers(self, prepared))
                return prepared
        except (SQLAlchemyError, ValueError, OSError):
            raise AuthorityManagementError('artifact_unavailable') from None

    def _subject(self, db, key, installation_id, prepared, *, proposed_configuration=None, diagnostics=None):
        from backend.applications.authority.composition import resolve_queries
        try:
            queries = resolve_queries(self, db, key, installation_id, prepared,
                proposed_configuration=proposed_configuration)
            result = _compose(db, installation_id, *prepared, key,
                proposed_configuration=proposed_configuration, queries=queries)
        except _Unavailable as exc:
            if diagnostics is not None:
                definition = prepared.package.application_extension
                if exc.issue.reason == 'connector_binding_unavailable':
                    for connector in definition.connectors:
                        if exc.issue.scope == f'connector:{connector.connector_id}':
                            raise ConnectorSetupRequired(connector.connector_id, prepared.pin.sha256) from None
                elif exc.issue.reason == 'configuration_unresolved' and exc.issue.scope is None and definition.connectors:
                    # A partial first setup can fail schema validation before
                    # resource resolution. Name a prerequisite only if both its
                    # required field and its binding are demonstrably absent.
                    config = db.scalar(select(ApplicationExtensionInstallation.configuration).where(
                        ApplicationExtensionInstallation.id == installation_id))
                    bound = set(db.scalars(select(ApplicationConnectorBinding.connector_id).where(
                        ApplicationConnectorBinding.application_installation_id == installation_id)))
                    for c in definition.connectors:
                        if (isinstance(config, dict) and c.connector_id not in bound
                                and f'connector:{c.connector_id}' not in definition.optional_resources
                                and any(k and k not in config for k in (c.destination_config_key, c.credential_ref_config_key))):
                            raise ConnectorSetupRequired(c.connector_id, prepared.pin.sha256) from None
            raise AuthorityManagementError('unsupported_authority') from None
        except AuthorityManagementError:
            raise AuthorityManagementError('unsupported_authority') from None
        subject = result.subject
        if subject is not None and subject.has_executable_frontend and prepared.built_ui_sha256:
            value = subject.model_dump(mode='json')
            value['binding']['candidate']['built_ui_sha256'] = prepared.built_ui_sha256
            value['blockers'] = [item for item in value['blockers'] if item != 'frontend_authority_unresolved']
            subject = _parse(type(subject), value)
        if subject is None or subject.blockers or (subject.has_executable_frontend and not prepared.built_ui_sha256):
            raise AuthorityManagementError("unsupported_authority")
        if diagnostics is not None:
            diagnostics.extend(item.model_dump(mode='json') for item in result.optional_unavailable)
        return subject

    def _native_review(self, db, key, installation_id, binding, native_id, *, ui):
        native = _load(db, key, "native", db.get(Native, _identifier(native_id), populate_existing=True), native_id)
        administrator_approved = (
            native["state"] == "administrator_approved"
            and native["data"].get("review_kind") == "authenticated_administrator_package_consent"
            and native["data"].get("accepts_native_host_risk") is True
        )
        if ((native["state"] != "reviewed_native" and not administrator_approved)
                or native["installation_id"] != installation_id
                or _canonical_bytes(native["data"]["binding"]) != _canonical_bytes(binding)):
            raise AuthorityManagementError("native_review_unavailable")
        if ui and native['data'].get('accepts_same_origin_ui_risk') is not True:
            raise AuthorityManagementError("native_review_unavailable")
        return native, administrator_approved

    def _policy(self, db, key, subject, native_id):
        ui = subject.has_executable_frontend
        native, administrator_approved = self._native_review(db, key,
            int(subject.binding.principal.application_installation_id), _native_binding(subject), native_id, ui=ui)
        scopes = tuple(sorted(_subject_scopes(subject)))
        # Exact peer reads and sessions are explicit selectable subsets. Keep
        # every older family's existing required-scope semantics unchanged.
        required = () if administrator_approved else tuple(scope for scope in scopes
            if scope not in subject.optional_resources and not (subject.subject_version >= 9 and scope.startswith('peer:')
                or subject.subject_version == 10 and scope.startswith('session:')
                or scope.startswith('query:')))
        model = {1: CorePolicyEvidenceV1, 2: CorePolicyEvidenceV2, 3: CorePolicyEvidenceV3, 4: CorePolicyEvidenceV4, 5: CorePolicyEvidenceV5, 6: CorePolicyEvidenceV6, 7: CorePolicyEvidenceV7, 8: CorePolicyEvidenceV8, 9: CorePolicyEvidenceV9, 10: CorePolicyEvidenceV10, 11: CorePolicyEvidenceV11, 12: CorePolicyEvidenceV12}[subject.subject_version]
        evidence = model(evidence_version=subject.subject_version, binding=subject.binding,
            optional_resources=subject.optional_resources,
            policy_revision=native["revision"], trust_revision=native["revision"],
            trust_class="administrator_approved_artifact" if administrator_approved else "reviewed_local_artifact",
            execution_class="administrator_approved_native" if administrator_approved else "reviewed_native",
            execution_profile=("supervised_administrator_approved_native" if administrator_approved else "supervised_reviewed_native") + ("_ui_v1" if ui else "_v1"), profile_revision="1",
            native_review_revision=native["revision"], isolation_proof_revision=None,
            required_scopes=required, **_resources(subject))
        result = evaluate_authority_policy(subject, evidence)
        if not result.policy_resolved:
            raise AuthorityManagementError("policy_unavailable")
        return native, result.policy

    @contextmanager
    def _write(self, installation_id, actor_token, request_id, operation, request):
        request_id = _identifier(request_id)
        request_hash = hashlib.sha256(b"3mm:m20:authority-request:v1\x00" + _canonical_bytes({
            "installation_id": installation_id, "operation": operation, "request": request})).hexdigest()
        try:
            # Lock order: key -> DB guard -> current actor -> application. Hold
            # through commit, never through network/helper/artifact validation.
            with self.keys.locked() as key, Session(self.engine) as db, authority_transaction(db) as mutation:
                try:
                    actor = list(_actor(db, actor_token))
                except PolicyReviewStoreError:
                    raise AuthorityManagementError("actor_unavailable") from None
                existing = db.get(Action, request_id)
                if existing is not None:
                    receipt = _load(db, key, "action", existing, request_id)
                    if (receipt["installation_id"] != installation_id or receipt["data"]["request_hash"] != request_hash
                            or receipt["data"]["actor"] != actor):
                        raise AuthorityManagementError("request_conflict")
                    yield db, key, mutation, actor, {**receipt["data"]["result"], "replayed": True, "historical": True}
                    return
                current = read_application_authority(db, installation_id)
                mutation.lock_application(current)
                result = {}
                yield db, key, mutation, actor, result
                data = {"request_hash": request_hash, "actor": actor, "operation": operation, "result": result}
                _save(db, key, "action", Action(request_id=request_id, installation_id=installation_id),
                    _envelope("action", request_id, installation_id, "recorded", data))
                audit_result = result
                if operation in {"consent_preview", "command_rebind_preview"}:
                    audit_result = {name: result[name] for name in
                        ("preview_id", "revision", "fingerprint", "artifact_sha256", "built_ui_sha256")
                        if name in result}
                db.add(AuditLog(user_id=actor[0], action="APPLICATION_AUTHORITY_" + operation.upper(),
                    entity_type="application_extension", entity_name=current.module_id,
                    changes={"request_id": request_id, **audit_result}))
                db.flush()
                mutation.advance_guard_revision()
        except AuthorityManagementError:
            raise
        except (AuthorityReviewKeyError, SQLAlchemyError, ValueError, TypeError, KeyError, AttributeError, OSError):
            raise AuthorityManagementError() from None

    def record_native_review(self, installation_id, *, actor_token, request_id, artifact_sha256,
            review_document_sha256, native_code_review_completed, accepts_native_host_risk,
            accepts_same_origin_ui_risk=False, built_ui_sha256=None):
        """LOCAL administrative code-review attestation; deliberately NO HTTP route.

        The operator actually reviews the exact code and supplies its review
        document digest. This is explicit native trust, NOT verified isolation or
        publisher ownership, and cannot approve any permission plan by itself.
        """
        if native_code_review_completed is not True or accepts_native_host_risk is not True:
            raise AuthorityManagementError("native_review_required")
        request = {"artifact_sha256": _digest(artifact_sha256), "review_document_sha256": _digest(review_document_sha256)}
        if accepts_same_origin_ui_risk is not False or built_ui_sha256 is not None:
            if accepts_same_origin_ui_risk is not True:
                raise AuthorityManagementError('ui_review_required')
            request.update(accepts_same_origin_ui_risk=True, built_ui_sha256=_digest(built_ui_sha256))
        prepared = self._prepare(installation_id)
        with self._write(installation_id, actor_token, request_id, "native_review", request) as (db, key, mutation, actor, result):
            if result:
                return result
            subject = self._subject(db, key, installation_id, prepared)
            if subject.binding.candidate.sha256 != artifact_sha256:
                raise AuthorityManagementError("artifact_changed")
            if subject.has_executable_frontend:
                if not request.get('accepts_same_origin_ui_risk') or built_ui_sha256 != subject.binding.candidate.built_ui_sha256:
                    raise AuthorityManagementError('ui_review_required')
            elif accepts_same_origin_ui_risk or built_ui_sha256 is not None:
                raise AuthorityManagementError('invalid_request')
            identifier = new_authority_generation()
            value = _envelope("native", identifier, installation_id, "reviewed_native", {
                "binding": _native_binding(subject), "actor": actor, **request,
                "review_kind": "authenticated_local_manual_code_review", "isolation_proven": False})
            _save(db, key, "native", Native(review_id=identifier, installation_id=installation_id), value)
            result.update(native_review_id=identifier, native_revision=value["revision"], permission_approval="not_evaluated")
        return result

    @authority_failure_span('authority.ui_trust')
    def require_ui_trust(self, installation_id, built_ui_sha256):
        """Code trust only: never approve resource grants or human route access."""
        expected = _digest(built_ui_sha256)
        prepared = self._prepare(installation_id)  # Filesystem I/O outside key/DB guard.
        with self.keys.read_locked() as key, _read_snapshot(self.engine) as db:
            self._require_ui_trust_in_snapshot(db, key, installation_id, expected, prepared)

    @authority_failure_span('authority.ui_trust')
    def _require_ui_trust_in_snapshot(self, db, key, installation_id, expected, prepared):
        # Native-code approval is independent of service-resource availability.
        # Re-read identity/recovery and authenticate both records at every boundary;
        # do not reconstruct connector/device/storage policy just to verify UI code.
        from backend.applications.authority.context import AuthorityArtifact
        if prepared.package.compiled_ui is None or prepared.built_ui_sha256 != expected:
            raise AuthorityManagementError('artifact_changed')
        try:
            with authority_failure_span('authority.snapshot'):
                guard, _, principal = _resolve_code_identity(db, installation_id, *prepared, registration_key=key)
        except (SQLAlchemyError, ValueError):
            raise AuthorityManagementError('artifact_changed') from None
        binding = {'principal': principal.model_dump(mode='json'),
            'artifact': AuthorityArtifact(version=prepared.pin.version, sha256=prepared.pin.sha256,
                built_ui_sha256=expected).model_dump(mode='json'), 'recovery_generation': guard.generation}
        grant = _load(db, key, 'grant', db.get(Grant, installation_id), installation_id)
        native, _ = self._native_review(db, key, installation_id, binding, grant['data']['native_review_id'], ui=True)
        if native['revision'] != grant['data']['native_revision']:
            raise AuthorityManagementError('native_review_unavailable')

    @contextmanager
    def ui_trust_write(self, installation_id, built_ui_sha256, actor_token, request_id, request):
        """Short current-administrator write lease; no service-resource grant.

        Immutable files are prepared before key -> authority guard -> actor/app.
        Callers must check their route/action and lock the target in this Session.
        Never perform filesystem, helper or network work inside the lease.
        """
        from backend.artifacts.compiled_ui import load_compiled_ui_artifact, CompiledUiBuildError
        expected = _digest(built_ui_sha256)
        prepared = self._prepare(installation_id)
        try:
            artifact = load_compiled_ui_artifact(prepared.package)
        except (CompiledUiBuildError, OSError, ValueError):
            raise AuthorityManagementError('artifact_unavailable') from None
        if artifact.built_ui_sha256 != expected or artifact.source_sha256 != prepared.package.sha256:
            raise AuthorityManagementError('artifact_changed')
        with self._write(installation_id, actor_token, request_id, 'ui_administration', request) as (db, key, mutation, actor, receipt):
            self._require_ui_trust_in_snapshot(db, key, installation_id, expected, prepared)
            yield db, mutation, actor, prepared.package, receipt

    @contextmanager
    def ui_trust_snapshot(self, installation_id, built_ui_sha256):
        """Share one current key -> read snapshot with the M21 UI checks.

        Prepare immutable files first. Never open another connection while the
        yielded reader can block a SQLite writer's commit. Code trust is still
        separate from human permissions and the live M20 session resource grant.
        """
        from backend.artifacts.compiled_ui import load_compiled_ui_artifact, CompiledUiBuildError

        expected = _digest(built_ui_sha256)
        prepared = self._prepare(installation_id)
        try:
            artifact = load_compiled_ui_artifact(prepared.package)
        except (CompiledUiBuildError, OSError, ValueError):
            raise AuthorityManagementError('artifact_unavailable') from None
        if (artifact.source_sha256 != prepared.package.sha256
                or artifact.built_ui_sha256 != expected
                or prepared.built_ui_sha256 != expected):
            raise AuthorityManagementError('artifact_changed')
        with self.keys.read_locked() as key, _read_snapshot(self.engine) as db:
            self._require_ui_trust_in_snapshot(db, key, installation_id, expected, prepared)
            proof = _UiTrustSnapshot(db, installation_id, artifact, db.get_transaction())
            proof.action_loader = lambda request_id: _load(db, key, 'action', db.get(Action, request_id), request_id)
            db.info[_UI_TRUST_SNAPSHOT] = proof
            try:
                yield db
            finally:
                proof.active = False
                db.info.pop(_UI_TRUST_SNAPSHOT, None)

    @contextmanager
    def invocation_transaction(self, db, installation_id, *, fence=None):
        """One invocation policy boundary: key first, then this caller Session.

        Immutable code is prepared before the lease. The optional lifecycle
        fence obtains the caller's write position before policy reads, avoiding
        SQLite read-to-write upgrades against a pending SDK writer. No helper,
        application IPC or response wait may run inside this context.
        A compiled UI gets an exact code proof; other packages keep their
        existing policy checks. The yielded read-only key is live only here.
        This never substitutes for human permissions or resource grants.
        """
        from backend.artifacts.compiled_ui import load_compiled_ui_artifact, CompiledUiBuildError
        if (db.in_transaction() or db.get_bind().engine is not self.engine
                or _UI_TRUST_SNAPSHOT in db.info):
            raise AuthorityManagementError('snapshot_backend_unsupported')
        prepared = self._prepare(installation_id)
        artifact = None
        if prepared.package.compiled_ui is not None:
            try:
                artifact = load_compiled_ui_artifact(prepared.package)
            except (CompiledUiBuildError, OSError, ValueError):
                raise AuthorityManagementError('artifact_unavailable') from None
            if (artifact.source_sha256 != prepared.package.sha256
                    or artifact.built_ui_sha256 != prepared.built_ui_sha256):
                raise AuthorityManagementError('artifact_changed')
        with self.keys.read_locked() as key:
            proof = None
            try:
                with authority_failure_span('authority.snapshot'):
                    if fence is not None:
                        fence()
                    elif self.engine.dialect.name == 'sqlite':
                        # Legacy sqlite3 does not BEGIN for SELECT. The code proof
                        # must belong to a real snapshot, not just an ORM wrapper.
                        db.connection().exec_driver_sql('BEGIN')
                if artifact is not None:
                    self._require_ui_trust_in_snapshot(db, key, installation_id,
                        artifact.built_ui_sha256, prepared)
                    proof = _UiTrustSnapshot(db, installation_id, artifact, db.get_transaction())
                    db.info[_UI_TRUST_SNAPSHOT] = proof
                with authority_failure_span('authority.ui_policy'):
                    yield key
            finally:
                if proof is not None:
                    proof.active = False
                    db.info.pop(_UI_TRUST_SNAPSHOT, None)
                # End the reader/writer BEFORE releasing the key lease. Never
                # leave a caller snapshot blocking another key owner's commit.
                _rollback_before_key_release(db)

    def create_review(self, installation_id, *, actor_token, request_id, native_review_id, scopes):
        # Validate bounded identifiers before storage; the Core-resolved subject
        # selects the internal version, never an HTTP caller's version hint.
        requested_version = 12 if any(str(scope).startswith('query:') for scope in scopes) else 11 if any(str(scope).startswith('task:') for scope in scopes) else 10
        requested = _parse({10: AuthoritySelectionV10, 11: AuthoritySelectionV11, 12: AuthoritySelectionV12}[requested_version], {'selection_version': requested_version, 'scopes': scopes})
        request_version = 12 if requested.selection_version == 12 else 11 if requested.selection_version == 11 else 10 if any(scope.startswith('session:') for scope in requested.scopes) else 9 if any(scope.startswith('peer:') for scope in requested.scopes) else 8 if any(scope.startswith('status:') for scope in requested.scopes) else 7 if 'platform:installation.identity.read' in requested.scopes else 6 if any(scope.startswith('checkpoint:') for scope in requested.scopes) else 5 if any(scope.startswith('storage:relational_') for scope in requested.scopes) else 4 if any(scope.startswith('storage:') for scope in requested.scopes) else 3 if any(scope.startswith('publication:') for scope in requested.scopes) else (
            2 if any(scope.startswith('event:') for scope in requested.scopes) else 1)
        request_selection = _parse({1: AuthoritySelectionV1, 2: AuthoritySelectionV2, 3: AuthoritySelectionV3, 4: AuthoritySelectionV4, 5: AuthoritySelectionV5, 6: AuthoritySelectionV6, 7: AuthoritySelectionV7, 8: AuthoritySelectionV8, 9: AuthoritySelectionV9, 10: AuthoritySelectionV10, 11: AuthoritySelectionV11, 12: AuthoritySelectionV12}[request_version],
            {'selection_version': request_version, 'scopes': scopes})
        request = {"native_review_id": _identifier(native_review_id), "selection": request_selection.model_dump(mode="json")}
        prepared = self._prepare(installation_id)
        with self._write(installation_id, actor_token, request_id, "review", request) as (db, key, mutation, actor, result):
            if result:
                return result
            subject = self._subject(db, key, installation_id, prepared)
            selection_model = {1: AuthoritySelectionV1, 2: AuthoritySelectionV2, 3: AuthoritySelectionV3, 4: AuthoritySelectionV4, 5: AuthoritySelectionV5, 6: AuthoritySelectionV6, 7: AuthoritySelectionV7, 8: AuthoritySelectionV8, 9: AuthoritySelectionV9, 10: AuthoritySelectionV10, 11: AuthoritySelectionV11, 12: AuthoritySelectionV12}[subject.subject_version]
            selection = _parse(selection_model, {'selection_version': subject.subject_version, 'scopes': scopes})
            native, policy = self._policy(db, key, subject, native_review_id)
            boot, now = _clock()
            context_model = {1: AuthorityReviewContextV1, 2: AuthorityReviewContextV2, 3: AuthorityReviewContextV3, 4: AuthorityReviewContextV4, 5: AuthorityReviewContextV5, 6: AuthorityReviewContextV6, 7: AuthorityReviewContextV7, 8: AuthorityReviewContextV8, 9: AuthorityReviewContextV9, 10: AuthorityReviewContextV10, 11: AuthorityReviewContextV11, 12: AuthorityReviewContextV12}[subject.subject_version]
            context = context_model(context_version=subject.subject_version, **subject.binding.model_dump(exclude={"recovery_generation"}),
                policy=policy, issued_at_ms=now, expires_at_ms=now + 900_000, **_resources(subject))
            context = _parse(context_model, context)
            review = review_authority_context(context, selection, now_ms=now)
            if not review.reviewable:
                raise AuthorityManagementError("selection_not_allowed")
            identifier = new_authority_generation()
            value = _envelope("plan", identifier, installation_id, "review_required", {
                "subject": subject.model_dump(mode="json"), "context": context.model_dump(mode="json"),
                "selection": selection.model_dump(mode="json"), "fingerprint": review.context_fingerprint,
                "native_review_id": native_review_id, "native_revision": native["revision"], "boot_id": boot})
            _save(db, key, "plan", Plan(plan_id=identifier, installation_id=installation_id), value)
            result.update(plan_id=identifier, revision=value["revision"], fingerprint=review.context_fingerprint,
                state=value["state"], scopes=list(selection.scopes), expires_in_seconds=900,
                resources={name: [item.model_dump(mode='json') for item in items] for name, items in _resources(subject).items()},
                artifact_sha256=subject.binding.candidate.sha256,
                execution_class='reviewed_native', isolation_proven=False)
        return result

    def _current_plan(self, db, key, installation_id, prepared, plan_id, expected_revision, fingerprint):
        row = db.get(Plan, _identifier(plan_id), populate_existing=True)
        plan = _load(db, key, "plan", row, plan_id)
        if (plan["state"] == "review_choices_only" or plan["installation_id"] != installation_id
                or plan["revision"] != _identifier(expected_revision)):
            raise AuthorityManagementError("stale_review")
        subject = self._subject(db, key, installation_id, prepared)
        if (_canonical_bytes(plan["data"]["subject"], schema_paths=_subject_schema_paths(plan['data']['subject']))
                != _canonical_bytes(subject.model_dump(mode="json"),
                    schema_paths=_schema_paths(type(subject), subject.model_dump(mode='json')))):
            raise AuthorityManagementError("stale_review")
        native, policy = self._policy(db, key, subject, plan["data"]["native_review_id"])
        context = _parse_versioned(AuthorityReviewContextV1, AuthorityReviewContextV2, plan["data"]["context"], 'context_version', AuthorityReviewContextV3, AuthorityReviewContextV4, AuthorityReviewContextV5, AuthorityReviewContextV6, AuthorityReviewContextV7, AuthorityReviewContextV8, AuthorityReviewContextV9, AuthorityReviewContextV10, AuthorityReviewContextV11, AuthorityReviewContextV12)
        selection = _parse_versioned(AuthoritySelectionV1, AuthoritySelectionV2, plan["data"]["selection"], 'selection_version', AuthoritySelectionV3, AuthoritySelectionV4, AuthoritySelectionV5, AuthoritySelectionV6, AuthoritySelectionV7, AuthoritySelectionV8, AuthoritySelectionV9, AuthoritySelectionV10, AuthoritySelectionV11, AuthoritySelectionV12)
        boot, now = _clock()
        review = review_authority_context(context, selection, now_ms=now)
        if (boot != plan["data"]["boot_id"] or not review.reviewable
                or _digest(fingerprint) != review.context_fingerprint or fingerprint != plan["data"]["fingerprint"]
                or native["revision"] != plan["data"]["native_revision"] or context.policy != policy):
            raise AuthorityManagementError("stale_review")
        return row, plan, subject, selection

    def decide(self, installation_id, *, actor_token, request_id, plan_id, expected_revision, fingerprint, decision):
        if decision not in {"approve", "deny", "apply"}:
            raise AuthorityManagementError("invalid_request")
        request = {"plan_id": _identifier(plan_id), "expected_revision": _identifier(expected_revision), "fingerprint": _digest(fingerprint)}
        prepared = self._prepare(installation_id)
        with self._write(installation_id, actor_token, request_id, decision, request) as (db, key, mutation, actor, result):
            if result:
                return result
            row, plan, subject, selection = self._current_plan(db, key, installation_id, prepared, plan_id, expected_revision, fingerprint)
            if plan["state"] != ("approved_pending_apply" if decision == "apply" else "review_required"):
                raise AuthorityManagementError("stale_review")
            plan["revision"] = new_authority_generation()
            plan["state"] = {"approve": "approved_pending_apply", "deny": "denied", "apply": "applied"}[decision]
            plan["data"][decision + "_actor"] = actor
            if decision == "apply":
                current = read_application_authority(db, installation_id)
                installation = db.get(ApplicationExtensionInstallation, installation_id, populate_existing=True)
                if current.mode == 'compatibility' and (installation.enabled or installation.status != 'disabled'):
                    raise AuthorityManagementError('disabled_adoption_required')
                from backend.applications.commands.broker import invalidate_commands
                invalidate_commands(db, installation_id)
                resulting = mutation.set_application_mode(current, "enforced")
                grant = db.get(Grant, installation_id, populate_existing=True)
                revision = grant.revision + 1 if grant is not None else 1
                if grant is None:
                    grant = Grant(installation_id=installation_id, revision=revision)
                grant.revision = revision
                value = _envelope("grant", installation_id, installation_id, "active", {
                    "subject": subject.model_dump(mode="json"), "selection": selection.model_dump(mode="json"),
                    "plan_id": plan_id, "fingerprint": fingerprint, "grant_revision": revision,
                    "authority_epoch": resulting.epoch, "native_review_id": plan["data"]["native_review_id"],
                    "native_revision": plan["data"]["native_revision"],
                    "policy": plan['data']['context']['policy']})
                _save(db, key, "grant", grant, value)
                result.update(grant_revision=revision, authority_epoch=resulting.epoch)
            _save(db, key, "plan", row, plan)
            result.update(plan_id=plan_id, revision=plan["revision"], fingerprint=fingerprint, state=plan["state"])
        return result

    def revoke_native_review(self, installation_id, *, actor_token, request_id,
            native_review_id, expected_revision):
        request = {'native_review_id': _identifier(native_review_id), 'expected_revision': _identifier(expected_revision)}
        with self._write(installation_id, actor_token, request_id, 'native_revoke', request) as (db, key, mutation, actor, result):
            if result:
                return result
            row = db.get(Native, native_review_id, populate_existing=True)
            value = _load(db, key, 'native', row, native_review_id)
            if (value['installation_id'] != installation_id or value['revision'] != expected_revision
                    or value['state'] != 'reviewed_native'):
                raise AuthorityManagementError('stale_native_review')
            value.update(state='revoked', revision=new_authority_generation())
            _save(db, key, 'native', row, value)
            current = read_application_authority(db, installation_id)
            if current.mode != 'compatibility':
                from backend.applications.commands.broker import invalidate_commands
                invalidate_commands(db, installation_id)
                mutation.set_application_mode(current, 'review_required')
            result.update(native_review_id=native_review_id, revision=value['revision'], state='revoked')
        return result

    @contextmanager
    def native_activation(self, installation_id, artifact_sha256, configuration, expected_guard):
        """Same reviewed artifact only; lease spans pre-helper DB admission only.

        Lifecycle always replaces execution epochs. Confirmed same-artifact
        stop/start can rebind unchanged saved consent to the fresh execution.
        A changed artifact/configuration still requires explicit new consent.
        """
        prepared = self._prepare(installation_id)
        with self.keys.locked() as key:
            with _read_snapshot(self.engine) as db:
                from backend.applications.authority.metadata import read_authority_guard
                if read_authority_guard(db) != expected_guard:
                    raise AuthorityManagementError("stale_review")
                subject = self._subject(db, key, installation_id, prepared)
                if getattr(subject, 'relational', ()):
                    raise AuthorityManagementError('relational_runtime_unavailable')
                if prepared.pin.active_version is None:
                    # An inert candidate always needs current, effective-for-this-
                    # stopped-instance consent. Returning to previously trusted
                    # bytes must not resurrect an old or subsequently revoked grant.
                    grant = self._require_current_grant(db, key, installation_id, prepared)
                else:
                    grant = _load(db, key, "grant", db.get(Grant, installation_id), installation_id)
                self._policy(db, key, subject, grant["data"]["native_review_id"])
                proposed = key._fingerprint_in_snapshot(db, subject.binding.principal, configuration)
                if artifact_sha256 != subject.binding.candidate.sha256 or proposed != subject.binding.configuration:
                    raise AuthorityManagementError("staged_authority_not_supported")
            yield key

    def revoke(self, installation_id, *, actor_token, request_id, expected_revision):
        request = {"expected_revision": _identifier(expected_revision)}
        with self._write(installation_id, actor_token, request_id, "revoke", request) as (db, key, mutation, actor, result):
            if result:
                return result
            grant = db.get(Grant, installation_id, populate_existing=True)
            value = _load(db, key, "grant", grant, installation_id)
            if value["revision"] != expected_revision or value["state"] != "active":
                raise AuthorityManagementError("stale_grant")
            value.update(state="revoked", revision=new_authority_generation())
            from backend.applications.commands.broker import invalidate_commands
            invalidate_commands(db, installation_id)
            current = mutation.set_application_mode(read_application_authority(db, installation_id), "review_required")
            _save(db, key, "grant", grant, value)
            result.update(state="revoked", revision=value["revision"], authority_epoch=current.epoch)
        return result

    def _require_current_grant(self, db, key, installation_id, prepared):
        subject = self._subject(db, key, installation_id, prepared)
        current = read_application_authority(db, installation_id)
        row = db.get(Grant, installation_id, populate_existing=True)
        grant = _load(db, key, "grant", row, installation_id)
        data = grant["data"]
        from backend.applications.authority.context import AuthorityPolicy, AuthorityPolicyV4, AuthorityPolicyV5, AuthorityPolicyV6, AuthorityPolicyV7, AuthorityPolicyV8, AuthorityPolicyV9, AuthorityPolicyV10, AuthorityTaskPolicyV11, AuthorityQueryPolicyV12
        approved = _parse_versioned(PolicySubjectV1, PolicySubjectV2, data["subject"], 'subject_version', PolicySubjectV3, PolicySubjectV4, PolicySubjectV5, PolicySubjectV6, PolicySubjectV7, PolicySubjectV8, PolicySubjectV9, PolicySubjectV10, PolicySubjectV11, PolicySubjectV12)
        native, _policy = self._policy(db, key, subject, data["native_review_id"])
        # Re-evaluate the exact approved binding with the CURRENT Core adapter.
        # Its old baseline is not rewritten to pretend this was a fresh approval.
        # Resource equality below separately pins today's effective resources.
        _, approved_policy = self._policy(db, key, approved, data['native_review_id'])
        selection = _parse_versioned(AuthoritySelectionV1, AuthoritySelectionV2, data["selection"], 'selection_version', AuthoritySelectionV3, AuthoritySelectionV4, AuthoritySelectionV5, AuthoritySelectionV6, AuthoritySelectionV7, AuthoritySelectionV8, AuthoritySelectionV9, AuthoritySelectionV10, AuthoritySelectionV11, AuthoritySelectionV12)
        if (current.mode != "enforced" or grant["state"] != "active" or row.revision != data["grant_revision"]
                or current.epoch != data["authority_epoch"] or native["revision"] != data["native_revision"]
                or approved_policy != _parse({4: AuthorityPolicyV4, 5: AuthorityPolicyV5, 6: AuthorityPolicyV6, 7: AuthorityPolicyV7, 8: AuthorityPolicyV8, 9: AuthorityPolicyV9, 10: AuthorityPolicyV10, 11: AuthorityTaskPolicyV11, 12: AuthorityQueryPolicyV12}.get(approved.subject_version, AuthorityPolicy), data['policy'])
                or selection.selection_version != approved.subject_version
                or _resource_identity(subject, required_only=True) != _resource_identity(approved, required_only=True)):
            raise AuthorityManagementError("grant_not_current")
        return grant

    def _require_grant(self, db, key, installation_id, prepared, scope):
        grant = self._require_current_grant(db, key, installation_id, prepared)
        if (scope not in grant["data"]["selection"]["scopes"]
                or scope in prepared.package.application_extension.optional_resources
                and not optional_scope_current(self._subject(db, key, installation_id, prepared), grant, scope)):
            raise AuthorityManagementError("grant_not_current")
        return grant

    def inspect(self, installation_id):
        prepared = self._prepare(installation_id)
        try:
            status, probe = self._inspect_reviewable(installation_id, prepared)
            if probe is not None:
                from backend.applications.queries.transport import QueryRuntimeProbe
                if isinstance(probe, QueryRuntimeProbe):
                    from backend.config import get_settings
                    from backend.applications.resources.providers import observe
                    state = observe('query', get_settings().applications)
                    prepared = self._prepare(installation_id)
                    status, _ = self._inspect_reviewable(installation_id, prepared, query_observation=state)
                    return status
                from backend.applications.relational.authority import observe_runtime_status
                # Signed metadata only, outside BOTH Core snapshot and key lease.
                # Re-read the artifact and current authority after IPC; a status
                # observation is never an invocation ticket or execution permit.
                hello = observe_runtime_status(probe)
                prepared = self._prepare(installation_id)
                status, _ = self._inspect_reviewable(
                    installation_id, prepared, observation=(probe, hello))
            return status
        except AuthorityReviewKeyError:
            blocker = "review_key_unavailable"
        except AuthorityManagementError as exc:
            if exc.reason != "unsupported_authority":
                raise
            blocker = "unsupported_authority"
        # Installed status is not an approval. Do not need a review key to show
        # the actual mode, but still require a verified artifact and valid Core
        # metadata in a fresh read-only snapshot. Never interpret unsigned grants.
        with _read_snapshot(self.engine) as db:
            read_authority_guard(db)
            _core_identity(db)
            application = read_application_authority(db, installation_id)
            pin = _package_pin(db, installation_id)
            if pin != prepared[0]:
                raise AuthorityManagementError("artifact_unavailable")
            row = db.get(Grant, installation_id)
            return {"installation_id": installation_id, "mode": application.mode,
                "installation_status": pin.status, "installation_enabled": pin.enabled,
                "artifact_sha256": pin.sha256, "scopes": [], "native_reviews": [],
                "grant_revision": row.revision if row else None,
                "grant_record_revision": None, "grant_effective": False,
                "grant_state": "unavailable" if row else None,
                "review_available": False, "review_blockers": [blocker],
                "execution_class": "reviewed_native_only", "isolation_proven": False}

    def _inspect_reviewable(self, installation_id, prepared, *, observation=None, query_observation=None):
        # Status authenticates existing records; it cannot seal or approve one.
        # Share verification with HTTP/SDK readers, but still exclude key changes.
        with self.keys.read_locked() as key, _read_snapshot(self.engine) as db:
            subject = self._subject(db, key, installation_id, prepared)
            runtime_blockers = []
            row = db.get(Grant, installation_id)
            grant = None
            if row is not None:
                try:
                    grant = _load(db, key, "grant", row, installation_id)
                except (AuthorityManagementError, AuthorityReviewKeyError, ValueError, TypeError, KeyError, AttributeError):
                    # Historical seals after rotation may be unreadable. Status
                    # can offer a fresh review, but never treats them as authority.
                    pass
            native_reviews = []
            for native_row in db.scalars(select(Native).where(
                    Native.installation_id == installation_id,
                    Native.key_id == subject.binding.configuration.key_id)
                    .order_by(Native.created_at.desc(), Native.review_id).limit(32)):
                try:
                    native, _ = self._policy(db, key, subject, native_row.review_id)
                except (AuthorityManagementError, AuthorityReviewKeyError, ValueError, TypeError, KeyError, AttributeError):
                    continue  # A read-only chooser cannot promote stale/corrupt proof.
                native_reviews.append({'native_review_id': native_row.review_id,
                    'revision': native['revision']})
            effective = False
            access_saved = False
            if grant and grant["state"] == "active":
                try:
                    self._require_current_grant(db, key, installation_id, prepared)
                    access_saved = True
                    effective = prepared[0].status == "active"
                except (AuthorityManagementError, AuthorityReviewKeyError, ValueError, TypeError, KeyError, AttributeError):
                    pass
            installation = db.get(ApplicationExtensionInstallation, installation_id)
            probe = None
            if getattr(subject, 'relational', ()):
                if effective and installation.enabled:
                    from backend.applications.relational.authority import (
                        runtime_status_binding, require_runtime_status,
                    )
                    try:
                        if observation is None:
                            probe = runtime_status_binding(db, installation_id, prepared, grant)
                            effective = False  # No green status before the live observation.
                        else:
                            require_runtime_status(db, installation_id, prepared, grant, observation)
                    except (AuthorityManagementError, AuthorityReviewKeyError, ValueError,
                            TypeError, KeyError, AttributeError, OSError):
                        effective = False
                if not effective:
                    runtime_blockers.append('relational_runtime_unavailable')
            if getattr(subject, "sessions", ()):
                from backend.applications.sessions.runtimes import session_runtimes
                selected = set(grant["data"]["selection"]["scopes"]) if grant else set()
                sessions = [resource for resource in subject.sessions
                    if f"session:{resource.declaration.binding_id}:open" in selected
                    and f"session:{resource.declaration.binding_id}:open" not in subject.optional_resources]
                if not effective or any(not session_runtimes(db.get_bind()).available(db,
                        resource.model_dump(mode="json")) for resource in sessions):
                    effective = False
                    runtime_blockers.append("session_runtime_not_connected")
            if getattr(subject, 'queries', ()) and grant and any(
                    scope.startswith('query:') for scope in grant['data']['selection']['scopes']):
                if effective and installation.enabled and query_observation is None:
                    from backend.applications.queries.transport import QueryRuntimeProbe
                    probe = QueryRuntimeProbe()
                if query_observation != 'ready':
                    effective = False
                    runtime_blockers.append('query_runtime_not_connected')
            return {"installation_id": installation_id, "mode": subject.binding.baseline.enforcement_mode,
                "installation_status": installation.status, "installation_enabled": installation.enabled,
                "native_reviews": native_reviews,
                "artifact_sha256": subject.binding.candidate.sha256, "scopes": sorted(_subject_scopes(subject)),
                "grant_revision": row.revision if row else None, "grant_record_revision": grant["revision"] if grant else None,
                "grant_effective": effective and installation.enabled,
                "access_saved": access_saved,
                "grant_state": grant["state"] if grant else ('unavailable' if row else None),
                "review_available": True, "review_blockers": [],
                "execution_class": "reviewed_native_only", "isolation_proven": False,
                **({'runtime_blockers': runtime_blockers} if runtime_blockers else {})}, probe


def configured_manager(engine):
    from backend.config import get_settings
    from backend.version import core_version
    settings = get_settings()
    default = Path(engine.url.database).resolve().parent / "authority-review" if engine.dialect.name == "sqlite" else Path("/var/lib/3mm/core/authority-review")
    directory = Path(os.environ.get("THREE_MM_AUTHORITY_REVIEW_KEY_DIR", str(default)))
    return ApplicationAuthorityManager(engine, uploads_root=settings.backend.uploads_dir,
        core_version=core_version(), review_key_directory=directory, key_lock_wait_seconds=0.25)


@contextmanager
def public_form_authority(db, installation_id):
    """Current sealed review for the resource-free Public Web form profile only."""
    if db.new or db.dirty or db.deleted:
        raise AuthorityManagementError('unsupported_authority')
    db.rollback()  # End routing read before acquiring the review key.
    manager = configured_manager(db.get_bind().engine)
    prepared = manager._prepare(installation_id)
    routes = prepared.package.application_extension.public_http_routes
    if len(routes) != 1 or routes[0].form_operation_id is None:
        raise AuthorityManagementError('unsupported_authority')
    artifact = None
    if prepared.package.compiled_ui is not None:
        from backend.artifacts.compiled_ui import load_compiled_ui_artifact
        artifact = load_compiled_ui_artifact(prepared.package)
        if not prepared.built_ui_sha256 or artifact.built_ui_sha256 != prepared.built_ui_sha256:
            raise AuthorityManagementError('artifact_changed')
    with manager.keys.read_locked() as key, authority_transaction(db):
        grant = manager._require_current_grant(db, key, installation_id, prepared)
        if grant['data'].get('public_form_route') != routes[0].route_id:
            raise AuthorityManagementError('public_form_disabled')
        # The current grant pins the exact native/UI build. Hand the gateway a
        # session-local proof rather than opening a second key/DB transaction.
        if artifact is None:
            yield prepared.pin
        else:
            proof = _UiTrustSnapshot(db, installation_id, artifact, db.get_transaction())
            db.info[_UI_TRUST_SNAPSHOT] = proof
            try:
                yield prepared.pin
            finally:
                proof.active = False
                db.info.pop(_UI_TRUST_SNAPSHOT, None)


@contextmanager
def effect_admission(db, installation_id, scope):
    """Key/guard stay held through caller's durable admission, never HTTP I/O.

    Compatibility is unchanged. Opt-in grants never fall back to legacy access.
    Caller MUST commit its queue/attempt/one-use permit before close/release.
    """
    if isinstance(scope, str) and scope.startswith('query:'):
        raise ValueError('Application queries require the dedicated Runtime adapter')
    if isinstance(scope, str) and scope.startswith('session:'):
        raise ValueError('Sessions require the dedicated current-user authority adapter')
    if isinstance(scope, str) and scope.startswith('peer:'):
        # Exact reads use the dedicated key -> guard -> peer-row adapter, never
        # this generic lease, legacy list, signer or mutation fallback.
        raise ValueError('Peer reads require the dedicated adapter')
    if isinstance(scope, str) and scope.startswith('storage:relational_'):
        # These grants are review metadata until the bounded transaction/lifecycle
        # adapter exists. Never issue a compatibility or generic effect lease.
        raise ValueError('Relational storage runtime is not implemented')
    try:
        with db.no_autoflush:
            mode = db.scalar(select(ApplicationExtensionInstallation.authority_mode).where(ApplicationExtensionInstallation.id == installation_id))
    except SQLAlchemyError as error:
        reason = _admission_busy_reason(error)
        if reason is None:
            raise
        db.rollback()
        raise AuthorityAdmissionUnavailable(reason) from None
    if mode == "compatibility":
        def release():
            pass
        release.definition, release.compatibility = None, True
        yield release
        return
    if mode != "enforced":
        raise ValueError("Application resource grant is unavailable or stale")
    if db.new or db.dirty or db.deleted:
        raise ValueError('Application authority admission requires a clean session')
    # End any ownership/routing reader before preparing code or waiting for the
    # review key. A pending writer must never be blocked by our old snapshot.
    db.rollback()
    db.expire_all()
    released = False
    try:
        manager = configured_manager(db.get_bind().engine)
        prepared = manager._prepare(installation_id)  # ZIP outside key/guard.
        with ExitStack() as lease:
            # Command/connector/event admission verifies seals but never signs.
            # Its DB write fence still serializes durable admission. A shared
            # key lease excludes rotation and grant changes without also
            # blocking unrelated UI readers during this admission.
            verify_only = isinstance(scope, str) and scope.startswith(('command:', 'connector:', 'event:'))
            key = lease.enter_context(manager.keys.read_locked() if verify_only else manager.keys.locked())
            # LIFO: finish/roll back this caller's transaction BEFORE the key,
            # including policy/caller exceptions and early explicit release.
            lease.callback(_rollback_before_key_release, db)
            if db.execute(update(CoreAuthorityGuard).where(CoreAuthorityGuard.singleton_id == 1)
                    .values(revision=CoreAuthorityGuard.revision)).rowcount != 1:
                raise AuthorityManagementError()
            grant = manager._require_grant(db, key, installation_id, prepared, scope)
            installation = db.get(ApplicationExtensionInstallation, installation_id, populate_existing=True)
            if not installation.enabled or installation.status != "active":
                raise AuthorityManagementError("installation_inactive")
            def release():
                nonlocal released
                released = True
                lease.close()  # Durable attempt/queue/permit committed first.
            release.definition, release.compatibility = prepared[1].application_extension, False
            release.approved_scopes = frozenset(grant["data"]["selection"]["scopes"])
            release.publications = prepared[1].application_publications
            if grant["data"]["subject"]["subject_version"] in {7, 8, 9, 10}:
                from backend.applications.authority.context import ResolvedIdentityScope
                # _require_grant re-resolved today's full public identity and
                # compared it to this exact sealed subject under the same guard.
                release.identities = tuple(_parse(ResolvedIdentityScope, item)
                    for item in grant["data"]["subject"]["identities"])
            if grant["data"]["subject"]["subject_version"] in {8, 9, 10}:
                from backend.applications.authority.context import ResolvedStatusScope
                release.status_projections = tuple(_parse(ResolvedStatusScope, item)
                    for item in grant["data"]["subject"]["status_projections"])
            if isinstance(scope, str) and scope.startswith('checkpoint:') and scope.endswith(':write'):
                checkpoint_recorded = False

                def record_checkpoint_write(checkpoint_id, expected_revision, revision):
                    """Bounded machine audit only, never a value/receipt/replay key."""
                    nonlocal checkpoint_recorded
                    if (released or checkpoint_recorded or type(checkpoint_id) is not str
                            or re.fullmatch(r'[a-z][a-z0-9_]{0,95}', checkpoint_id) is None
                            or scope != f'checkpoint:{checkpoint_id}:write'
                            or type(expected_revision) is not int or type(revision) is not int
                            or not 0 <= expected_revision < MAX_INTEGER
                            or revision != expected_revision + 1):
                        raise ValueError('Checkpoint audit metadata is invalid')
                    # Never prune evidential action records in an SDK operation.
                    # A full journal needs explicit Core maintenance, not overwrite.
                    count = db.scalar(select(func.count()).select_from(Action).where(
                        Action.installation_id == installation_id))
                    if type(count) is not int or count >= MAX_CHECKPOINT_ACTIONS_PER_INSTALLATION:
                        raise ValueError('Checkpoint action journal is full')
                    current = read_application_authority(db, installation_id)
                    principal = {
                        'core_installation_id': _core_identity(db),
                        'application_installation_id': str(installation_id),
                        'incarnation': current.incarnation, 'module_id': current.module_id,
                    }
                    record_id = new_authority_generation()
                    _save(db, key, 'action', Action(request_id=record_id, installation_id=installation_id),
                        _envelope('action', record_id, installation_id, 'completed', {
                            'operation': 'checkpoint_put', 'actor': ['application', str(installation_id)],
                            'principal': principal, 'scope': scope,
                            'package_artifact_sha256': prepared[0].sha256,
                            'checkpoint_id': checkpoint_id, 'expected_revision': expected_revision,
                            'revision': revision,
                        }))
                    checkpoint_recorded = True

                release.record_checkpoint_write = record_checkpoint_write
            yield release
    except (AuthorityManagementError, AuthorityReviewKeyError, SQLAlchemyError, ValueError, OSError) as error:
        if released:
            raise
        db.rollback()
        reason = _admission_busy_reason(error)
        if reason is not None:
            raise AuthorityAdmissionUnavailable(reason) from None
        raise ValueError("Application resource grant is unavailable or stale") from None


def lock_compatibility_admission(db, installation, *, required=False):
    """Linearize legacy connector admission against adoption/disable/rotation.

    Row-only lock: no later guard acquisition in this path. Admission committed
    before adoption may finish; adoption cannot recall an already admitted POST.
    """
    if installation.authority_mode != "compatibility":
        if required:
            raise ValueError("Application changed before legacy admission")
        return
    changed = db.execute(update(ApplicationExtensionInstallation).where(
        ApplicationExtensionInstallation.id == installation.id,
        ApplicationExtensionInstallation.authority_mode == "compatibility",
        ApplicationExtensionInstallation.authority_epoch == installation.authority_epoch,
        ApplicationExtensionInstallation.module_package_id == installation.module_package_id,
        ApplicationExtensionInstallation.enabled.is_(True),
        ApplicationExtensionInstallation.status == "active")
        .values(authority_epoch=ApplicationExtensionInstallation.authority_epoch,
            updated_at=ApplicationExtensionInstallation.updated_at)
        .execution_options(synchronize_session=False)).rowcount
    if changed != 1:
        raise ValueError("Application changed before connector admission")
