"""The refusals and headers shared by the API operations, in the OpenAPI document.

A route's own answers are declared on the route. What it answers because of what it
depends on (a credential, a request body, the capsule store) is read here from those
dependencies, so a new route is documented without repeating them. ``/scim/v2`` has its
own credential and its own error body. Nothing here changes an answer.
"""

from __future__ import annotations

import json
from typing import Any, Final

from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from pydantic.json_schema import models_json_schema

from novafabric._admission_mark import ADMISSION_BUSY, ADMISSION_HEADER
from novafabric._route_params import plain_template
from novafabric.serve.admission import dependency_calls
from novafabric.server.auth import verify_token
from novafabric.server.deps import get_capsule_store, require_local_capsules
from novafabric.server.key_binding import WORKSPACE_HEADER
from novafabric.server.quotas import QUOTA_WARNING_HEADER, enforce_storage_quota
from novafabric.server.resource_schemas import DetailError, StepUpError
from novafabric.server.routes.scim import SCIM_MEDIA_TYPE, require_scim_token
from novafabric.server.schemas import CHALLENGE_HEADERS, ErrorEnvelope
from novafabric.server.scim_schemas import ScimErrorBody

__all__ = ["install_openapi_document"]

_REF: Final[str] = "#/components/schemas/{model}"
_ENVELOPE: Final[dict[str, str]] = {"$ref": _REF.format(model=ErrorEnvelope.__name__)}
_DETAIL: Final[dict[str, str]] = {"$ref": _REF.format(model=DetailError.__name__)}
_STEP_UP: Final[dict[str, str]] = {"$ref": _REF.format(model=StepUpError.__name__)}
_SCIM_ERROR: Final[dict[str, str]] = {"$ref": _REF.format(model=ScimErrorBody.__name__)}
_FRAMEWORK_422: Final[dict[str, str]] = {"$ref": "#/components/schemas/HTTPValidationError"}

_RETRY_AFTER: Final[dict[str, Any]] = {
    "description": "Seconds to wait before a retry.",
    "schema": {"type": "integer"},
}
_QUOTA_WARNING: Final[dict[str, Any]] = {
    "description": "Present when a soft storage quota is exceeded: `<kind> <usage>/<limit>`.",
    "schema": {"type": "string"},
}


def _refusal(
    description: str,
    *schemas: dict[str, str],
    media_type: str = "application/json",
    headers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    schema: dict[str, Any] = schemas[0] if len(schemas) == 1 else {"anyOf": list(schemas)}
    answer: dict[str, Any] = {
        "description": description,
        "content": {media_type: {"schema": schema}},
    }
    if headers:
        answer["headers"] = headers
    return answer


def _rate_limit_header(description: str) -> dict[str, Any]:
    return {"description": description, "schema": {"type": "integer"}}


#: Shared answers, by component name.
_RESPONSES: Final[dict[str, dict[str, Any]]] = {
    "MalformedBody": _refusal(
        "Invalid request parameters or body. A body that cannot be decoded at all is "
        "answered with `detail` instead of the error envelope.",
        _ENVELOPE,
        _DETAIL,
    ),
    "Unauthenticated": _refusal(
        "Missing or invalid bearer token.", _ENVELOPE, headers=CHALLENGE_HEADERS
    ),
    "UnauthenticatedOrStale": _refusal(
        "Missing or invalid bearer token; or, with step-up authentication on, a sign-in "
        "older than its limit (`detail.code` is `step_up_required`).",
        _ENVELOPE,
        _STEP_UP,
        headers=CHALLENGE_HEADERS,
    ),
    "ScimUnauthenticated": _refusal(
        "Missing or invalid provisioning token.",
        _SCIM_ERROR,
        media_type=SCIM_MEDIA_TYPE,
        headers=CHALLENGE_HEADERS,
    ),
    "ScimDisabled": _refusal("SCIM is not enabled on this server.", _DETAIL),
    "Forbidden": _refusal(
        "Authenticated but not permitted: a missing role, or a workspace-bound API key "
        "used outside its workspace.",
        _ENVELOPE,
    ),
    "PayloadTooLarge": _refusal(
        "The request body, or a capsule file the route reads, exceeds a size limit.", _ENVELOPE
    ),
    "TooManyRequests": _refusal(
        "`rate_limited`, with `Retry-After` and the `X-RateLimit-*` headers, when rate "
        "limiting is on; or `quota_exceeded`, without them, when a hard storage quota is "
        "reached.",
        _ENVELOPE,
        headers={
            "Retry-After": _RETRY_AFTER,
            "X-RateLimit-Limit": _rate_limit_header("The most requests one burst may hold."),
            "X-RateLimit-Remaining": _rate_limit_header("Requests left in the current burst."),
            "X-RateLimit-Reset": _rate_limit_header("Seconds until the burst is full again."),
        },
    ),
    "NotWithObjectStore": _refusal(
        "Not supported when capsules are kept in an object store "
        "(`unsupported_with_object_store`).",
        _ENVELOPE,
    ),
    "CapsuleIntegrity": _refusal(
        "The stored capsule failed its integrity check and is not served "
        "(`capsule_integrity_failed`).",
        _ENVELOPE,
    ),
    "Unavailable": _refusal(
        "The server cannot answer now: it is busy, the registry or the capsule store "
        "did not answer or cannot be written, or the audit log cannot take the record of "
        "the call (`audit_unavailable`, nothing was done); or a new credential's record was "
        "lost, and it was withdrawn (`credential_withdrawn`) or is still live "
        "(`credential_not_withdrawn`, named in `details`). `Retry-After` is present when "
        "the server knows how long to wait.",
        _ENVELOPE,
        headers={
            "Retry-After": _RETRY_AFTER,
            ADMISSION_HEADER: {
                "description": f"`{ADMISSION_BUSY}` when the request was refused before any of "
                "it was handled, so sending it again is safe.",
                "schema": {"type": "string"},
            },
        },
    ),
}

_WORKSPACE_PARAMETER: Final[dict[str, Any]] = {
    "name": WORKSPACE_HEADER,
    "in": "header",
    "required": False,
    "schema": {"type": "string"},
    "description": (
        "The workspace slug the caller means to act in. Read only for a workspace-bound "
        "API key while binding is enforced: another workspace is refused with 403. A "
        "`workspace` query parameter is checked the same way."
    ),
}


def _component(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/responses/{name}"}


def _shared_refusals(calls: set[Any], *, has_body: bool) -> dict[str, str]:
    """``status -> component name`` for a route that depends on *calls*."""
    found = {"429": "TooManyRequests"}
    if has_body:
        found |= {"400": "MalformedBody", "413": "PayloadTooLarge", "503": "Unavailable"}
    if verify_token in calls:
        found |= {"401": "Unauthenticated", "403": "Forbidden", "503": "Unavailable"}
    if any(hasattr(call, "step_up_action") for call in calls):
        found["401"] = "UnauthenticatedOrStale"
    if get_capsule_store in calls:
        found |= {"500": "CapsuleIntegrity", "503": "Unavailable"}
    if require_local_capsules in calls:
        found["501"] = "NotWithObjectStore"
    if require_scim_token in calls:
        # A body that cannot be decoded is this route's own 400, which it declares.
        found.pop("400", None)
        found |= {"401": "ScimUnauthenticated", "404": "ScimDisabled"}
    return found


def _add_shared(responses: dict[str, Any], status: str, name: str) -> None:
    """Add a shared refusal; one the route declares keeps its own description."""
    declared = responses.get(status)
    if declared is None:
        responses[status] = _component(name)
        return
    shared = _RESPONSES[name]
    if name == "ScimDisabled":
        declared["description"] += f" Or: {shared['description']}"
        declared["content"] = {**declared["content"], **shared["content"]}
        return
    # The same media type is one body; SCIM's own media type is a second one.
    declared["content"] = {**declared.get("content", {}), **shared["content"]}
    if "headers" in shared:
        declared["headers"] = {**shared["headers"], **declared.get("headers", {})}


def _tidy_declared(responses: dict[str, Any]) -> None:
    for status, answer in responses.items():
        entry = answer.get("content", {}).get("application/json")
        if entry is None:
            continue
        reference = entry.get("schema", {}).get("$ref")
        if status == "422" and reference == _ENVELOPE["$ref"]:
            # FastAPI's own check of the request answers with its own body.
            entry["schema"] = {"anyOf": [_FRAMEWORK_422, _ENVELOPE]}
        elif reference is not None:
            # A declared model lands on top of the free-form object that FastAPI infers
            # from a ``dict`` return annotation; the reference alone says it all.
            entry["schema"] = {"$ref": reference}


def _describe(operation: dict[str, Any], calls: set[Any]) -> None:
    responses = operation["responses"]
    _tidy_declared(responses)
    refusals = _shared_refusals(calls, has_body="requestBody" in operation)
    for status, name in refusals.items():
        _add_shared(responses, status, name)
    if verify_token in calls:
        operation["security"] = [{"bearer": []}]
        operation.setdefault("parameters", []).append(
            {"$ref": f"#/components/parameters/{WORKSPACE_HEADER}"}
        )
    if require_scim_token in calls:
        operation["security"] = [{"scim": []}]
    if enforce_storage_quota in calls:
        for status, answer in responses.items():
            if status.startswith("2"):
                answer.setdefault("headers", {})[QUOTA_WARNING_HEADER] = _QUOTA_WARNING


def _complete(app: FastAPI, document: dict[str, Any]) -> None:
    components = document.setdefault("components", {})
    _, extra = models_json_schema(
        [
            (model, "serialization")
            for model in (ErrorEnvelope, DetailError, StepUpError, ScimErrorBody)
        ],
        ref_template=_REF,
    )
    components["schemas"] = {**extra["$defs"], **components.get("schemas", {})}
    components["responses"] = _RESPONSES
    components["parameters"] = {WORKSPACE_HEADER: _WORKSPACE_PARAMETER}
    components["securitySchemes"] = {
        "bearer": {
            "type": "http",
            "scheme": "bearer",
            "description": "An OIDC token, an API key, an offline token or the local token.",
        },
        "scim": {
            "type": "http",
            "scheme": "bearer",
            "description": "The SCIM provisioning token (`NOVAFABRIC_SCIM_TOKEN`). It opens "
            "no other route.",
        },
    }
    for route in iter_route_contexts(app.routes):
        path = plain_template(str(route.path))
        dependant = getattr(route, "dependant", None)
        if not path.startswith(("/v0/", "/scim/v2/")) or dependant is None:
            continue
        calls = set(dependency_calls(dependant))
        for method in route.methods or ():
            operation = document["paths"].get(path, {}).get(method.lower())
            if operation is not None:
                _describe(operation, calls)


def install_openapi_document(app: FastAPI) -> None:
    """Make ``app.openapi()`` describe the shared refusals too."""
    generate = app.openapi

    def openapi() -> dict[str, Any]:
        if not app.openapi_schema:
            document = generate()
            # Kept only once complete: a failure must not leave a half-made document.
            app.openapi_schema = None
            _complete(app, document)
            # Copied: a YAML writer turns an object used twice into an alias.
            app.openapi_schema = json.loads(json.dumps(document))
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
