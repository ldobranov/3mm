"""Exact installed-package administrator consent, separate from manual code review.

Preview may create the missing Core-owned sealing key, but grants no package trust
or resources. Allow rechecks the current actor, package, resources and preview in
one key/authority transaction; it never starts a service or claims isolation.
"""
import hashlib
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.application_authority_grant import (
    ApplicationAuthorityPlan as Plan, ApplicationAuthorityGrant as Grant,
    ApplicationNativeReview as Native,
)
from backend.db.audit_log import AuditLog
from backend.db.module import ApplicationExtensionInstallation, ApplicationPermissionGrant
from backend.applications.authority import management as authority
from backend.applications.authority.context import _canonical_bytes, _authority_data_schema_paths, _schema_paths, _subject_schema_paths
from backend.applications.authority.keys import AuthorityReviewKeyError
from backend.applications.authority.policy_reviews import _actor, PolicyReviewStoreError
from backend.applications.authority.metadata import authority_transaction, read_application_authority

KIND = "administrator_package_consent"
TTL_MS = 900_000


def _bootstrap_key(manager, actor_token):
    # First provision only. Existing malformed/foreign/stale material is never
    # replaced. A crash between file creation/audit leaves infrastructure only.
    try:
        with Session(manager.engine) as db, authority_transaction(db):
            _actor(db, actor_token)
        try:
            manager.keys.identity()
            return
        except AuthorityReviewKeyError:
            identity = manager.keys.provision()
        with manager.keys.locked() as key, Session(manager.engine) as db, authority_transaction(db) as mutation:
            actor = _actor(db, actor_token)
            key._check(db)
            db.add(AuditLog(user_id=actor[0], action="APPLICATION_AUTHORITY_KEY",
                entity_type="core_authority", changes={"key_id": identity.key_id,
                    "operation": "consent_first_provision", "permission_approval": "not_evaluated"}))
            mutation.advance_guard_revision()
    except PolicyReviewStoreError:
        raise authority.AuthorityManagementError("actor_unavailable") from None


def _permissions(prepared):
    values = []
    for item in prepared.package.application_extension.permissions:
        values.append({"permission_id": item.permission_id, "name": item.label.en})
    return sorted(values, key=lambda item: item["permission_id"])


def _human_grants(db, installation_id, actor_id):
    return sorted(db.scalars(select(ApplicationPermissionGrant.permission_id).where(
        ApplicationPermissionGrant.application_installation_id == installation_id,
        ApplicationPermissionGrant.user_id == actor_id)))


def _saved_selection(manager, db, key, row, installation_id, subject):
    try:
        value = authority._load(db, key, "grant", row, installation_id)
        if value["state"] != "active":
            return None
        data = value["data"]
        approved = authority._parse(getattr(authority, 'PolicySubjectV' + str(data['subject']['subject_version'])), data['subject'])
        native, _ = manager._policy(db, key, subject, data["native_review_id"])
        if (authority._resource_identity(subject, required_only=True) != authority._resource_identity(approved, required_only=True)
                or native["revision"] != data["native_revision"]):
            return None
        return data
    except (authority.AuthorityManagementError, AuthorityReviewKeyError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _choice_digest(row):
    # Bind the hint to the *unchanged* historical row, not just its scope names.
    return hashlib.sha256(b'3mm:review-choices:v1\0' + _canonical_bytes(
        [row.installation_id, row.revision, row.key_id, row.seal,
         hashlib.sha256(row.payload.encode()).hexdigest()])).hexdigest()


def remember_review_choices(db, verify_prior_grant, key, previous_key_id):
    """Mark verified historical consent for display only. Never re-seal a grant."""
    rows = select(Grant).join(ApplicationExtensionInstallation,
        ApplicationExtensionInstallation.id == Grant.installation_id).where(Grant.key_id == previous_key_id,
        ApplicationExtensionInstallation.authority_mode == 'enforced').execution_options(yield_per=16)
    for row in db.scalars(rows):
        try:
            value = authority._verified_record(db, verify_prior_grant, 'grant', row, row.installation_id)
            if (value['state'] != 'active' or value['data'].get('consent_kind') != KIND
                    or value['data']['grant_revision'] != row.revision):
                continue
        except (authority.AuthorityManagementError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            continue  # Corrupt or obsolete history cannot prevent key recovery.
        digest = _choice_digest(row)
        identifier = digest[:32]
        if db.get(Plan, identifier) is None:
            marker = authority._envelope('plan', identifier, row.installation_id, 'review_choices_only',
                {'grant_sha256': digest})
            authority._save(db, key, 'plan', Plan(plan_id=identifier, installation_id=row.installation_id), marker)


def _recovered_connectors(db, key, row, subject):
    """Hints for the same connector, origin, credential and exact package.

    The rollback fence regenerates binding_revision, even for an unchanged
    destination. Ignore only that counter for display, never for execution.
    Other resource types require a fresh explicit selection after key loss.
    """
    try:
        digest = _choice_digest(row)
        hint = authority._load(db, key, 'plan', db.get(Plan, digest[:32]), digest[:32])
        if (hint['installation_id'] != row.installation_id or hint['state'] != 'review_choices_only'
                or hint['data'] != {'grant_sha256': digest}):
            return []
        data = json.loads(row.payload)['data']
        old = authority._parse(getattr(authority, 'PolicySubjectV' + str(data['subject']['subject_version'])), data['subject'])
        if old.binding.principal != subject.binding.principal or old.binding.candidate != subject.binding.candidate:
            return []
        previous = {item.declaration.connector_id: item for item in old.connectors}
        def destination(item):
            return item.model_dump(exclude={'stored': {'binding_revision'}})
        return [f'connector:{cid}' for item in subject.connectors
            if (cid := item.declaration.connector_id) in previous
            and f'connector:{cid}' in data['selection']['scopes']
            and destination(item) == destination(previous[cid])]
    except (authority.AuthorityManagementError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return []


def _fingerprint(data):
    return hashlib.sha256(b"3mm:administrator-package-consent:v1\x00"
        + _canonical_bytes(data, schema_paths=_authority_data_schema_paths(data))).hexdigest()


def preview(manager, installation_id, *, actor_token, request_id):
    authority._identifier(request_id)
    _bootstrap_key(manager, actor_token)
    prepared = manager._prepare(installation_id)
    with manager._write(installation_id, actor_token, request_id, "consent_preview", {}) as (db, key, mutation, actor, result):
        if result:
            return result
        unavailable = []
        subject = manager._subject(db, key, installation_id, prepared, diagnostics=unavailable)
        permissions = _permissions(prepared)
        current_human = _human_grants(db, installation_id, actor[0])
        installation = db.get(ApplicationExtensionInstallation, installation_id)
        prior = db.get(Grant, installation_id)
        saved = _saved_selection(manager, db, key, prior, installation_id, subject)
        scopes = sorted(authority._subject_scopes(subject))
        form = next((route for route in prepared.package.application_extension.public_http_routes
                     if route.form_operation_id), None)
        if saved is not None:
            selected = [scope for scope in saved['selection']['scopes'] if scope in scopes
                and authority.optional_scope_current(subject, {'data':saved}, scope)]
        elif prior is not None or installation.authority_mode == 'enforced':
            selected = (_recovered_connectors(db, key, prior, subject) if prior is not None
                and installation.authority_mode == 'enforced' and prior.key_id != subject.binding.configuration.key_id else [])
        else:
            selected = [scope for scope in scopes
                if scope not in {'storage:private_files_publish', 'storage:private_files_transform'}
                and not (form and scope.startswith('storage:private_files_'))
                and scope not in subject.optional_resources and not scope.startswith('query:')]
        known_permissions = [item["permission_id"] for item in permissions]
        user_saved = (bool(current_human) or bool(saved and saved.get("actor_user_id") == actor[0])
            or (saved is None and (prior is not None or installation.authority_mode == 'enforced')))
        selected_human = [item for item in current_human if item in known_permissions] if user_saved else known_permissions
        boot, now = authority._clock()
        identifier = authority.new_authority_generation()
        data = {"kind": KIND, "subject": subject.model_dump(mode="json"),
            "actor": actor, "guard_generation": mutation.guard.generation,
            "guard_revision": mutation.guard.revision + 1, "boot_id": boot,
            "issued_at_ms": now, "expires_at_ms": now + TTL_MS,
            "user_permissions": permissions, "current_user_grants": current_human}
        fingerprint = _fingerprint(data)
        data["fingerprint"] = fingerprint
        value = authority._envelope("plan", identifier, installation_id, "consent_preview", data)
        authority._save(db, key, "plan", Plan(plan_id=identifier, installation_id=installation_id), value)
        access_saved = saved is not None
        if form is not None:
            result['public_form'] = {'path': form.path,
                'enabled': bool(saved and saved.get('public_form_route') == form.route_id)}
        if access_saved and installation.active_version is None:
            # A recovered/unactivated candidate cannot renew an obsolete grant
            # as an ordinary disable/enable cycle can. Keep the saved choices
            # visible, but require explicit current consent before activation.
            try:
                manager._require_current_grant(db, key, installation_id, prepared)
            except (authority.AuthorityManagementError, AuthorityReviewKeyError, ValueError, TypeError, KeyError, AttributeError):
                access_saved = False
        result.update(consent_version=1, preview_id=identifier, revision=value["revision"],
            fingerprint=fingerprint, expires_in_seconds=TTL_MS // 1000,
            module_id=subject.binding.principal.module_id, installation_id=installation_id,
            artifact_sha256=subject.binding.candidate.sha256,
            built_ui_sha256=subject.binding.candidate.built_ui_sha256,
            scopes=scopes, selected_scopes=sorted(selected),
            optional_resources=list(subject.optional_resources),
            unavailable_resources=unavailable,
            resources={name: [item.model_dump(mode="json") for item in items]
                for name, items in authority._resources(subject).items()},
            user_permissions=permissions, selected_user_permissions=selected_human,
            access_saved=access_saved, installation_enabled=installation.enabled,
            installation_status=installation.status)
    return result


def allow(manager, installation_id, *, actor_token, request_id, preview_id,
        expected_revision, fingerprint, scopes, user_permissions, accept_native_code, enable_public_form=False):
    if accept_native_code is not True:
        raise authority.AuthorityManagementError("native_consent_required")
    request = {"preview_id": authority._identifier(preview_id),
        "expected_revision": authority._identifier(expected_revision), "fingerprint": authority._digest(fingerprint),
        "scopes": scopes, "user_permissions": user_permissions, "accept_native_code": True}
    if type(enable_public_form) is not bool:
        raise authority.AuthorityManagementError("invalid_request")
    if enable_public_form:
        request["enable_public_form"] = True
    if (type(scopes) is not list or any(type(item) is not str for item in scopes)
            or type(user_permissions) is not list or any(type(item) is not str for item in user_permissions)
            or len(user_permissions) > 96 or len(user_permissions) != len(set(user_permissions))):
        raise authority.AuthorityManagementError("invalid_request")
    prepared = manager._prepare(installation_id)
    with manager._write(installation_id, actor_token, request_id, "consent_allow", request) as (db, key, mutation, actor, result):
        if result:
            return result
        row = db.get(Plan, preview_id, populate_existing=True)
        plan = authority._load(db, key, "plan", row, preview_id)
        data = plan["data"]
        boot, now = authority._clock()
        if (plan["installation_id"] != installation_id or plan["state"] != "consent_preview"
                or plan["revision"] != expected_revision or data.get("kind") != KIND
                or data["actor"] != actor or data["boot_id"] != boot
                or not data["issued_at_ms"] <= now < data["expires_at_ms"]
                or data["guard_generation"] != mutation.guard.generation
                or data["guard_revision"] != mutation.guard.revision
                or data["fingerprint"] != fingerprint
                or _fingerprint({name: value for name, value in data.items() if name != "fingerprint"}) != fingerprint):
            raise authority.AuthorityManagementError("stale_review")
        subject = manager._subject(db, key, installation_id, prepared)
        permissions = _permissions(prepared)
        if (_canonical_bytes(data["subject"], schema_paths=_subject_schema_paths(data['subject']))
                != _canonical_bytes(subject.model_dump(mode="json"),
                    schema_paths=_schema_paths(type(subject), subject.model_dump(mode='json')))
                or data["user_permissions"] != permissions
                or data["current_user_grants"] != _human_grants(db, installation_id, actor[0])):
            raise authority.AuthorityManagementError("stale_review")
        known_scopes = set(authority._subject_scopes(subject))
        form = next((route for route in prepared.package.application_extension.public_http_routes
                     if route.form_operation_id), None)
        if enable_public_form and form is None:
            raise authority.AuthorityManagementError("selection_not_allowed")
        if set(scopes) - known_scopes or set(user_permissions) - {item["permission_id"] for item in permissions}:
            raise authority.AuthorityManagementError("selection_not_allowed")
        selection = authority._parse(getattr(authority, "AuthoritySelectionV" + str(subject.subject_version)),
            {"selection_version": subject.subject_version, "scopes": scopes})
        native_id = authority.new_authority_generation()
        native_data = {"binding": authority._native_binding(subject), "actor": actor,
            "review_kind": "authenticated_administrator_package_consent",
            "artifact_sha256": subject.binding.candidate.sha256,
            "accepts_native_host_risk": True, "accepts_same_origin_ui_risk": subject.has_executable_frontend,
            "isolation_proven": False}
        if subject.has_executable_frontend:
            native_data["built_ui_sha256"] = subject.binding.candidate.built_ui_sha256
        native = authority._envelope("native", native_id, installation_id, "administrator_approved", native_data)
        authority._save(db, key, "native", Native(review_id=native_id, installation_id=installation_id), native)
        _, policy = manager._policy(db, key, subject, native_id)
        if set(selection.scopes) - set(policy.allowed_scopes) or policy.required_scopes:
            raise authority.AuthorityManagementError("selection_not_allowed")
        # Optional consent still obeys the platform's exact resource contracts,
        # including whole relational profiles and canonical connector origins.
        context_model = getattr(authority, "AuthorityReviewContextV" + str(subject.subject_version))
        context = context_model(context_version=subject.subject_version,
            **subject.binding.model_dump(exclude={"recovery_generation"}), policy=policy,
            issued_at_ms=data["issued_at_ms"], expires_at_ms=data["expires_at_ms"],
            **authority._resources(subject))
        context = authority._parse(context_model, context)
        review = authority.review_authority_context(context, selection, now_ms=now)
        if not review.reviewable:
            raise authority.AuthorityManagementError("selection_not_allowed")
        from backend.applications.commands.broker import invalidate_commands
        invalidate_commands(db, installation_id)
        resulting = mutation.set_application_mode(read_application_authority(db, installation_id), "enforced")
        grant = db.get(Grant, installation_id, populate_existing=True)
        revision = grant.revision + 1 if grant is not None else 1
        if grant is None:
            grant = Grant(installation_id=installation_id, revision=revision)
        grant.revision = revision
        grant_data = {"subject": subject.model_dump(mode="json"), "selection": selection.model_dump(mode="json"),
            "plan_id": preview_id, "fingerprint": fingerprint, "grant_revision": revision,
            "authority_epoch": resulting.epoch, "native_review_id": native_id,
            "native_revision": native["revision"], "policy": policy.model_dump(mode="json"),
            "consent_kind": KIND, "actor_user_id": actor[0], "user_permissions": sorted(user_permissions)}
        if enable_public_form:
            grant_data["public_form_route"] = form.route_id
        value = authority._envelope("grant", installation_id, installation_id, "active", grant_data)
        authority._save(db, key, "grant", grant, value)
        current_grants = list(db.scalars(select(ApplicationPermissionGrant).where(
            ApplicationPermissionGrant.application_installation_id == installation_id,
            ApplicationPermissionGrant.user_id == actor[0])))
        existing = {item.permission_id for item in current_grants}
        for item in current_grants:
            if item.permission_id not in user_permissions:
                db.delete(item)
        for permission_id in set(user_permissions) - existing:
            db.add(ApplicationPermissionGrant(application_installation_id=installation_id,
                user_id=actor[0], permission_id=permission_id, granted_by=actor[0]))
        plan.update(state="consent_applied", revision=authority.new_authority_generation())
        data.update(allow_actor=actor, selected_scopes=list(selection.scopes), selected_user_permissions=sorted(user_permissions))
        authority._save(db, key, "plan", row, plan)
        installation = db.get(ApplicationExtensionInstallation, installation_id)
        result.update(consent_version=1, module_id=subject.binding.principal.module_id,
            installation_id=installation_id, saved=True, effective=False, preview_id=preview_id,
            grant_revision=revision, grant_record_revision=value["revision"], authority_epoch=resulting.epoch,
            installation_enabled=installation.enabled, installation_status=installation.status)
    # An observation failure after durable approval cannot turn approval into a
    # failed mutation. Runtime/provider availability remains separate from consent.
    try:
        status = manager.inspect(installation_id)
        result = {**result, "effective": status["grant_effective"]}
    except (authority.AuthorityManagementError, AuthorityReviewKeyError, ValueError, TypeError, KeyError, AttributeError, OSError):
        pass
    return result
