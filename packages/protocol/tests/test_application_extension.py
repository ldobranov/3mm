import pytest
from pydantic import ValidationError

from packages.protocol import (
    ApplicationExtensionV1,
    ApplicationRouteV1,
    ApplicationPublicHttpRequestV1,
    ApplicationPublicHttpResponseV1,
    public_http_request_schema_v1,
    public_http_response_schema_v1,
)
from packages.protocol.public_webhooks import webhook_delivery_input_schema, webhook_delivery_result_schema


def definition(**changes):
    value = {
        "application_extension_version": 1,
        "module_id": "org.3mm.workflow-reference",
        "version": "1.0.0",
        "service": {
            "artifact": "service/workflow_reference-1.0.0-py3-none-any.whl",
            "artifact_sha256": "a" * 64,
            "entrypoint": "workflow_reference.service:create_service",
            "health_operation_id": "health",
        },
        "permissions": [
            {
                "permission_id": "records_manage",
                "label": {"en": "Manage records"},
                "description": {"en": "Approve and update workflow records"},
            }
        ],
        "operations": [
            {
                "operation_id": "health",
                "kind": "query",
                "audiences": ["internal"],
                "idempotency": "forbidden",
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": ["ok", "ready"]}
                    },
                    "required": ["status"],
                    "additionalProperties": False,
                },
            },
            {
                "operation_id": "register",
                "kind": "command",
                "audiences": ["kiosk"],
                "idempotency": "required",
            },
            {
                "operation_id": "approve",
                "kind": "command",
                "audiences": ["operator", "administrator"],
                "required_permission": "records_manage",
                "idempotency": "required",
                "emitted_events": ["workflow.record.approved"],
            },
            {
                "operation_id": "process_scan",
                "kind": "command",
                "audiences": ["internal"],
                "idempotency": "required",
            },
            {
                "operation_id": "sync_job",
                "kind": "job",
                "audiences": ["internal"],
                "idempotency": "required",
            },
            {
                "operation_id": "retention_job",
                "kind": "job",
                "audiences": ["internal"],
                "idempotency": "required",
            },
            {
                "operation_id": "export_data",
                "kind": "command",
                "audiences": ["administrator"],
                "idempotency": "required",
            },
            {
                "operation_id": "erase_data",
                "kind": "command",
                "audiences": ["administrator"],
                "idempotency": "required",
            },
        ],
        "routes": [
            {
                "route_id": "registration",
                "entrypoint_id": "registration",
                "audience": "kiosk",
                "layout": "kiosk",
            },
            {
                "route_id": "operations",
                "entrypoint_id": "operations",
                "audience": "operator",
                "required_permissions": ["records_manage"],
            },
        ],
        "event_subscriptions": [
            {
                "subscription_id": "identifier_scans",
                "event_type": "identifier.scan.v1",
                "capability_id": "identifier.scan.v1",
                "handler_operation_id": "process_scan",
                "device_scope_config_key": "READER_DEVICE_ID",
            }
        ],
        "connectors": [
            {
                "connector_id": "business_api",
                "destination_config_key": "BUSINESS_API_URL",
                "allowed_schemes": ["http", "https"],
                "authentication": "basic",
                "credential_ref_config_key": "BUSINESS_API_CREDENTIAL",
                "supports_mutations": True,
            }
        ],
        "jobs": [
            {
                "job_id": "sync",
                "handler_operation_id": "sync_job",
                "interval_seconds": 60,
            },
            {
                "job_id": "retention",
                "handler_operation_id": "retention_job",
                "interval_seconds": 86400,
            },
        ],
        "storage": {
            "schema_revision": "0001",
            "migration_entrypoint": "workflow_reference.migrations:get_migrations",
            "classifications": ["private", "secret"],
            "contains_personal_data": True,
            "retention_operation_id": "retention_job",
            "export_operation_id": "export_data",
            "erasure_operation_id": "erase_data",
        },
    }
    value.update(changes)
    return value


@pytest.mark.parametrize('fault', ['unknown','duplicate','old_sdk','local_storage','wildcard','wrong_type'])
def test_optional_resources_are_exact_declared_supported_profile_requests(fault):
    value = definition()
    value['service']['sdk_version'] = '1.3'
    connector = 'connector:' + value['connectors'][0]['connector_id']
    value['optional_resources'] = [connector]
    if fault == 'unknown': value['optional_resources'] = ['connector:not_declared']
    if fault == 'duplicate': value['optional_resources'] *= 2
    if fault == 'old_sdk': value['service']['sdk_version'] = '1.0'
    if fault == 'local_storage': value['optional_resources'] = ['storage:relational_read']
    if fault == 'wildcard': value['optional_resources'] = ['connector:*']
    if fault == 'wrong_type': value['optional_resources'] = [True]
    with pytest.raises(ValidationError): ApplicationExtensionV1.model_validate(value)


def test_valid_application_extension_contract_covers_business_service_boundaries():
    application = ApplicationExtensionV1.model_validate(definition())

    assert application.service.sdk_version == "1.0"
    assert application.routes[0].audience == "kiosk"
    assert application.event_subscriptions[0].capability_id == "identifier.scan.v1"
    assert application.connectors[0].credential_ref_config_key == "BUSINESS_API_CREDENTIAL"
    assert application.storage.contains_personal_data is True


def test_unknown_or_executable_top_level_fields_are_rejected():
    value = definition(script="arbitrary code")

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ApplicationExtensionV1.model_validate(value)


def test_mutating_operations_require_idempotency():
    value = definition()
    value["operations"][1]["idempotency"] = "forbidden"

    with pytest.raises(ValidationError, match="require idempotency"):
        ApplicationExtensionV1.model_validate(value)


def test_operation_schemas_are_strict_objects():
    value = definition()
    value["operations"][0]["output_schema"] = {
        "type": "object",
        "properties": {},
        "additionalProperties": True,
    }

    with pytest.raises(ValidationError, match="forbid additional properties"):
        ApplicationExtensionV1.model_validate(value)


def test_operator_operations_and_routes_require_known_permissions():
    value = definition()
    value["operations"][2]["required_permission"] = "missing"

    with pytest.raises(ValidationError, match="unknown permission"):
        ApplicationExtensionV1.model_validate(value)

    value = definition()
    value["routes"][1]["required_permissions"] = ["missing"]
    with pytest.raises(ValidationError, match="unknown permission"):
        ApplicationExtensionV1.model_validate(value)


def test_kiosk_layout_and_internal_handlers_fail_closed():
    value = definition()
    value["routes"][0]["audience"] = "public"
    with pytest.raises(ValidationError, match="kiosk layout"):
        ApplicationExtensionV1.model_validate(value)

    value = definition()
    value["event_subscriptions"][0]["handler_operation_id"] = "approve"
    with pytest.raises(ValidationError, match="internal command"):
        ApplicationExtensionV1.model_validate(value)


def test_personal_data_requires_retention_export_and_erasure_operations():
    value = definition()
    value["storage"].pop("erasure_operation_id")

    with pytest.raises(ValidationError, match="personal data requires"):
        ApplicationExtensionV1.model_validate(value)


def test_connector_credentials_match_authentication_mode():
    value = definition()
    value["connectors"][0]["authentication"] = "none"

    with pytest.raises(ValidationError, match="credentials are required exactly"):
        ApplicationExtensionV1.model_validate(value)


@pytest.mark.parametrize(
    "artifact",
    ["../service.whl", "/service/service.whl", "service/service.py"],
)
def test_service_artifact_is_a_safe_wheel_path(artifact):
    value = definition()
    value["service"]["artifact"] = artifact

    with pytest.raises(ValidationError, match="safe wheel"):
        ApplicationExtensionV1.model_validate(value)


def public_http_definition():
    value = definition()
    value["operations"].append(
        {
            "operation_id": "render_public",
            "kind": "query",
            "audiences": ["public"],
            "idempotency": "forbidden",
            "input_schema": public_http_request_schema_v1(),
            "output_schema": public_http_response_schema_v1(),
        }
    )
    value["public_http_routes"] = [
        {
            "route_id": "public_item",
            "path": "/items/{slug}",
            "methods": ["GET", "HEAD"],
            "handler_operation_id": "render_public",
            "content_types": ["text/html; charset=utf-8", "application/xml"],
        }
    ]
    return value


def test_public_http_contract_is_optional_and_binds_only_isolated_public_queries():
    legacy = ApplicationExtensionV1.model_validate(definition())
    assert legacy.public_http_routes == ()

    application = ApplicationExtensionV1.model_validate(public_http_definition())
    route = application.public_http_routes[0]
    assert route.path == "/items/{slug}"
    assert route.methods == ("GET", "HEAD")
    assert route.max_response_bytes == 256 * 1024

    root = public_http_definition()
    root["public_http_routes"][0]["path"] = "/"
    assert ApplicationExtensionV1.model_validate(root).public_http_routes[0].path == "/"


@pytest.mark.parametrize(
    "path",
    [
        "items/{slug}",
        "/items//{slug}",
        "/items/{slug}/",
        "/items/{slug}/{slug}",
        "/items/{slug:.*}",
        "/items/%2e%2e/private",
        "/items/../private",
        "/items/bad path",
    ],
)
def test_public_http_route_templates_reject_ambiguous_or_unsafe_paths(path):
    value = public_http_definition()
    value["public_http_routes"][0]["path"] = path

    with pytest.raises(ValidationError, match="public HTTP route"):
        ApplicationExtensionV1.model_validate(value)


def test_public_http_routes_reject_duplicate_paths_and_ui_route_ids():
    value = public_http_definition()
    value["public_http_routes"].append(
        {**value["public_http_routes"][0], "route_id": "another_public"}
    )
    with pytest.raises(ValidationError, match="public HTTP paths"):
        ApplicationExtensionV1.model_validate(value)

    value = public_http_definition()
    value["public_http_routes"][0]["route_id"] = "operations"
    with pytest.raises(ValidationError, match="route IDs"):
        ApplicationExtensionV1.model_validate(value)


@pytest.mark.parametrize(
    "change, message",
    [
        ({"handler_operation_id": "missing"}, "unknown operation"),
        ({"handler_operation_id": "approve"}, "isolated public queries"),
    ],
)
def test_public_http_routes_require_declared_public_query_handlers(change, message):
    value = public_http_definition()
    value["public_http_routes"][0].update(change)

    with pytest.raises(ValidationError, match=message):
        ApplicationExtensionV1.model_validate(value)


def test_public_http_handlers_require_the_exact_versioned_transport_schemas():
    value = public_http_definition()
    handler = next(item for item in value["operations"] if item["operation_id"] == "render_public")
    handler["input_schema"] = {
        "type": "object", "properties": {}, "required": [], "additionalProperties": False
    }
    with pytest.raises(ValidationError, match="v1 request schema"):
        ApplicationExtensionV1.model_validate(value)

    value = public_http_definition()
    handler = next(item for item in value["operations"] if item["operation_id"] == "render_public")
    handler["output_schema"] = {
        "type": "object", "properties": {}, "required": [], "additionalProperties": False
    }
    with pytest.raises(ValidationError, match="v1 response schema"):
        ApplicationExtensionV1.model_validate(value)


def test_public_http_request_forwards_only_bounded_noncredential_headers():
    request = ApplicationPublicHttpRequestV1.model_validate(
        {
            "method": "GET",
            "path": "/items/test",
            "path_params": {"slug": "test"},
            "query": {"page": ["1"]},
            "headers": {"accept-language": "bg-BG"},
        }
    )
    assert request.path_params == {"slug": "test"}

    with pytest.raises(ValidationError, match="undeclared forwarded header"):
        ApplicationPublicHttpRequestV1.model_validate(
            {
                "method": "GET",
                "path": "/",
                "path_params": {},
                "query": {},
                "headers": {"authorization": "Bearer secret"},
            }
        )


def test_public_http_response_is_bounded_and_transport_headers_fail_closed():
    response = ApplicationPublicHttpResponseV1.model_validate(
        {
            "status": 200,
            "content_type": "text/html; charset=utf-8",
            "headers": {"Cache-Control": "public, max-age=60"},
            "body": "<h1>Hello</h1>",
        }
    )
    assert response.headers == {"cache-control": "public, max-age=60"}

    redirect = ApplicationPublicHttpResponseV1.model_validate(
        {"status": 301, "headers": {}, "location": "/items/new"}
    )
    assert redirect.location == "/items/new"

    with pytest.raises(ValidationError, match="header is not allowed"):
        ApplicationPublicHttpResponseV1.model_validate(
            {"status": 200, "headers": {"Set-Cookie": "session=bad"}}
        )
    with pytest.raises(ValidationError, match="require only a location"):
        ApplicationPublicHttpResponseV1.model_validate(
            {"status": 301, "headers": {}, "location": "/new", "body": "redirect"}
        )



def test_public_http_response_supports_bounded_cacheable_binary_assets():
    import base64

    payload = b"\x89PNG\r\n\x1a\n" + b"x" * 32
    response = ApplicationPublicHttpResponseV1.model_validate(
        {
            "status": 200,
            "content_type": "image/png",
            "headers": {"ETag": '"asset-v1"', "Cache-Control": "public, max-age=3600"},
            "body_base64": base64.b64encode(payload).decode("ascii"),
        }
    )
    assert base64.b64decode(response.body_base64) == payload

    cached = ApplicationPublicHttpResponseV1.model_validate(
        {"status": 304, "headers": {"ETag": '"asset-v1"'}}
    )
    assert cached.status == 304

    with pytest.raises(ValidationError, match="binary body requires a binary content type"):
        ApplicationPublicHttpResponseV1.model_validate(
            {
                "status": 200,
                "content_type": "text/html; charset=utf-8",
                "headers": {},
                "body_base64": base64.b64encode(payload).decode("ascii"),
            }
        )
    with pytest.raises(ValidationError, match="binary body is invalid"):
        ApplicationPublicHttpResponseV1.model_validate(
            {
                "status": 200,
                "content_type": "image/png",
                "headers": {},
                "body_base64": "not-base64!",
            }
        )


@pytest.mark.parametrize('reads,audience', [(['devices.list'], 'operator'), (['devices.list'], 'public'),
    (['host.inventory'], 'operator'), (['host.inventory'], 'public'), (['host.inventory'], 'kiosk'),
    (['host.inventory', 'host.inventory'], 'administrator'),
    (['host.provider'], 'operator'), (['host.provider'], 'public'),
    (['host.security'], 'operator'), (['host.security'], 'public'), (['host.security'], 'kiosk'),
    (['devices.detail', 'devices.detail'], 'administrator'), (['devices.delete'], 'administrator')])
def test_administration_reads_require_explicit_unique_administrator_declarations(reads, audience):
    with pytest.raises(ValueError):
        ApplicationRouteV1(route_id='devices', entrypoint_id='devices', audience=audience,
            required_permissions=('view',), administration_reads=reads)


@pytest.mark.parametrize('actions,audience', [(['modules.install'], 'public'), (['capabilities.invoke'], 'operator'),
    (['host.install'], 'operator'), (['host.configure'], 'public'), (['host.start'], 'kiosk'),
    (['host.tunnel_connect'], 'operator'), (['host.dns_change'], 'public'), (['host.access_change'], 'kiosk'),
    (['host.route_create'], 'operator'), (['host.route_create'], 'administrator'),
    (['host.route_publish'], 'operator'), (['host.route_publish'], 'administrator'),
    (['host.destination_add'], 'operator'), (['host.destination_add'], 'administrator'),
    (['host.destination_define'], 'administrator'), (['host.destination_define', 'host.destination_add'], 'operator'),
    (['host.destination_policy'], 'operator'), (['host.destination_policy'], 'administrator'),
    (['host.destination_retire'], 'operator'), (['host.destination_retire'], 'administrator'),
    (['host.tls_renew'], 'administrator'), (['host.tls_issue'], 'operator'), (['host.token_activate'], 'public'),
    (['host.token_revoke'], 'kiosk'), (['host.token_read'], 'administrator'),
    (['host.exec'], 'administrator'), (['host.stop','host.stop'], 'administrator'),
    (['modules.install','modules.install'], 'administrator'), (['devices.reset'], 'administrator')])
def test_administration_actions_are_closed_unique_and_administrator_only(actions,audience):
    with pytest.raises(ValueError):
        ApplicationRouteV1(route_id='manage',entrypoint_id='manage',audience=audience,
            administration_actions=actions,required_permissions=('manage',))


def webhook_definition():
    value = definition(routes=[], permissions=[], jobs=[], event_subscriptions=[], connectors=[])
    value["service"]["sdk_version"] = "1.3"
    value["storage"] = {key: value["storage"][key] for key in ("schema_revision", "migration_entrypoint")}
    value["operations"] = [value["operations"][0], dict(operation_id="receive_event", kind="command",
        audiences=["internal"], idempotency="required", audit="redacted",
        input_schema=webhook_delivery_input_schema(), output_schema=webhook_delivery_result_schema())]
    value["public_webhook"] = dict(contract_version=1, webhook_id="receive", path="/webhooks/demo",
                                  signature_profile="hmac_sha256_v1", handler_operation_id="receive_event")
    return value


def test_webhook_declaration_is_optional_and_has_an_exact_contract():
    value = webhook_definition()
    assert ApplicationExtensionV1.model_validate(value).model_dump(mode="json")["public_webhook"] == value["public_webhook"]
    del value["public_webhook"]
    assert "public_webhook" not in ApplicationExtensionV1.model_validate(value).model_dump(mode="json")


@pytest.mark.parametrize("change", [
    {"contract_version": True}, {"signature_profile": "none"}, {"path": "/api/webhooks"},
    {"path": "/webhooks/{tenant}"}, {"path": "/webhooks//demo"}, {"path": "/webhooks/%64emo"},
    {"handler_operation_id": "health"}, {"handler_operation_id": "missing"},
])
def test_invalid_webhook_declarations_are_rejected(change):
    value = webhook_definition()
    value["public_webhook"].update(change)
    with pytest.raises(ValidationError):
        ApplicationExtensionV1.model_validate(value)


@pytest.mark.parametrize("change", [
    {"audiences": ["public"]}, {"audit": "metadata"},
    {"input_schema": {"type": "object", "additionalProperties": False, "properties": {}}},
])
def test_webhook_handler_is_private_redacted_and_closed_schema(change):
    value = webhook_definition()
    value["operations"][1].update(change)
    with pytest.raises(ValidationError, match="exact dedicated"):
        ApplicationExtensionV1.model_validate(value)
