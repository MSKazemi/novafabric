"""SCIM 2.0 provisioning surface — /scim/v2 (ADR-0139, experimental).

RFC 7643/7644 subset (ADR-0139 P1–P3): discovery endpoints, the ``Users``
resource — create, read, list/filter, PATCH (deactivate), DELETE — and the
``Groups`` resource (create, read, list, PATCH, PUT full-replace, DELETE)
whose membership drives RBAC role grants via the operator-declared
``scim.group_role_map`` (ADR-0190 provenance rules).

Server-mode only and doubly opt-in: the endpoints return 404 unless
``server.scim.enabled`` is true in the server config *and* the dedicated
provisioning bearer token is configured via ``NOVAFABRIC_SCIM_TOKEN``.
The token is a distinct credential class from OIDC user tokens: it grants
provisioning only and is not a JWT, so it cannot authenticate to ``/v0/``.

SCIM defines its own media type (``application/scim+json``) and error
envelope (RFC 7644 §3.12), which this module honors verbatim instead of the
NovaFabric ``/v0/`` error model.

De-provisioning (``active: false`` or DELETE) revokes the subject's role
assignments through :mod:`novafabric.server.rbac_store` — the ADR-0060
last-admin lockout invariant is preserved: a SCIM deprovision that would
remove the last admin is refused with a SCIM 409 and no partial mutation.
Every mutation appends an event to the append-only provisioning audit log
(ADR-0139 D5).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from novafabric._names import name_problem
from novafabric.serve import audit
from novafabric.serve.safe_errors import client_error_text
from novafabric.server import rbac_store, scim_store, workspace_store
from novafabric.server.challenge import SCIM_REALM, bearer_challenge
from novafabric.server.config import ServerConfig
from novafabric.server.deps import DbPath
from novafabric.server.rbac_store import LastAdminError
from novafabric.server.route_audit import audited, chained
from novafabric.server.schemas import request_body
from novafabric.server.scim_schemas import (
    ScimErrorBody,
    ScimGroupList,
    ScimGroupRequest,
    ScimGroupResource,
    ScimPatchRequest,
    ScimResourceTypeList,
    ScimSchemaList,
    ScimServiceProviderConfig,
    ScimUserList,
    ScimUserReplacement,
    ScimUserRequest,
    ScimUserResource,
)
from novafabric.server.scim_store import DuplicateUserNameError, ScimUser

SCIM_MEDIA_TYPE = "application/scim+json"


class ScimResponse(JSONResponse):
    """JSON under the SCIM media type; as the router's class, also in the OpenAPI document."""

    media_type = SCIM_MEDIA_TYPE


router = APIRouter(prefix="/scim/v2", tags=["scim"], default_response_class=ScimResponse)

USER_URN = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_URN = "urn:ietf:params:scim:schemas:core:2.0:Group"
PATCH_OP_URN = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
LIST_RESPONSE_URN = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
ERROR_URN = "urn:ietf:params:scim:api:messages:2.0:Error"

#: The most resources of one list answer, as ``filter.maxResults`` advertises. A client
#: that asks for more, or for no number, gets this many and the true ``totalResults``.
MAX_PAGE_SIZE = 200
#: The most group members of one page: it ends early, after at least one group.
MAX_PAGE_MEMBERS = 100_000
#: The most members of one group. Every answer about a group holds all of them. One made
#: larger by an earlier version is still served, and can be made smaller or deleted.
MAX_GROUP_MEMBERS = MAX_PAGE_MEMBERS
#: SQLite takes no larger offset than a signed 64-bit integer.
_MAX_START_INDEX = 2**62

# RFC 7644 §3.4.2.2 — only the `attr eq value` subset is supported in v0.
_FILTER_RE = re.compile(
    r'^\s*(?P<attr>[A-Za-z]\w*)\s+eq\s+(?P<value>"[^"]*"|true|false)\s*$'
)


# ---------------------------------------------------------------------------
# SCIM error envelope + responses (RFC 7644 §3.12)
# ---------------------------------------------------------------------------


class _ScimError(Exception):
    """Raised by handlers; converted to the RFC 7644 error envelope."""

    def __init__(
        self, status_code: int, detail: str, scim_type: str | None = None
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.scim_type = scim_type


def _scim_error_response(exc: _ScimError) -> JSONResponse:
    body: dict[str, Any] = {
        "schemas": [ERROR_URN],
        "status": str(exc.status_code),
        "detail": exc.detail,
    }
    if exc.scim_type:
        body["scimType"] = exc.scim_type
    return ScimResponse(status_code=exc.status_code, content=body)


def scim_refusal(status_code: int, detail: str) -> JSONResponse:
    """An error in the RFC 7644 envelope, for a handler outside this module."""
    return _scim_error_response(_ScimError(status_code, detail))


async def scim_error_handler(request: Request, exc: _ScimError) -> JSONResponse:
    answer = _scim_error_response(exc)
    if exc.status_code == 401:
        answer.headers.update(bearer_challenge(request, realm=SCIM_REALM))
    return answer


def _scim_response(content: dict[str, Any], status_code: int = 200) -> JSONResponse:
    return ScimResponse(status_code=status_code, content=content)


# ---------------------------------------------------------------------------
# OpenAPI declarations (documentation only)
# ---------------------------------------------------------------------------

_ERROR_DESCRIPTIONS: dict[int, str] = {
    400: "The body, the filter or the page is not valid SCIM.",
    404: "No such user or group.",
    409: "The `userName` is taken (`uniqueness`), or the change would remove the last admin "
    "(`mutability`).",
    413: "The request body is too large, or the group would have more members than one "
    "group holds.",
    422: "The stored user cannot be read; the server log names it.",
}


def _answers(status: int, model: type[BaseModel] | None, *errors: int) -> dict[int | str, Any]:
    """A route's success body and its own refusals; the shared ones are added to the document."""
    declared: dict[int | str, Any] = {
        code: {"model": ScimErrorBody, "description": _ERROR_DESCRIPTIONS[code]}
        for code in errors
    }
    if model is not None:
        declared[status] = {"model": model}
    return declared


def _creates(model: type[BaseModel], *errors: int) -> dict[int | str, Any]:
    return {
        200: {"description": "Never answered: a created resource is the 201."},
        **_answers(201, model, 400, 409, *errors),
    }


def _takes(model: type[BaseModel]) -> dict[str, Any]:
    return request_body(model, media_types=(SCIM_MEDIA_TYPE, "application/json"))


def _list_parameters(attributes: tuple[str, ...]) -> dict[str, Any]:
    described = {
        "filter": ("string", f"`<attribute> eq <value>`, on {', '.join(attributes)}."),
        "startIndex": ("integer", "The first resource of the page, from 1."),
        "count": (
            "integer",
            f"The most resources to answer; at most, and by default, {MAX_PAGE_SIZE}.",
        ),
    }
    return {
        "parameters": [
            {
                "name": name,
                "in": "query",
                "required": False,
                "schema": {"type": kind},
                "description": text,
            }
            for name, (kind, text) in described.items()
        ]
    }


# ---------------------------------------------------------------------------
# Auth — provisioning-scoped bearer token (ADR-0139 D6)
# ---------------------------------------------------------------------------


def _token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:12]


async def require_scim_token(request: Request) -> str:
    """Gate every /scim/v2 route.

    Returns the actor identity string for the audit log.

    * SCIM not configured (flag off or no token) → 404, as if the feature
      did not exist (spec: *Scope*, normative).
    * Bad or missing bearer token → 401 SCIM error envelope.
    """
    config: ServerConfig = request.app.state.config
    if not config.scim_active:
        # Plain FastAPI 404 (not the SCIM envelope): when disabled the server
        # behaves exactly as if the feature did not exist (spec, normative).
        raise HTTPException(status_code=404, detail="Not Found")

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise _ScimError(401, "Missing or malformed Authorization header")
    presented = auth_header.removeprefix("Bearer ").strip()
    expected = config.scim_token or ""
    if not secrets.compare_digest(presented.encode(), expected.encode()):
        raise _ScimError(401, "Invalid provisioning token")
    return f"scim-token:{_token_fingerprint(expected)}"


_Actor = Annotated[str, Depends(require_scim_token)]


async def _json_body(request: Request) -> Any:
    """The decoded body, or a SCIM 400."""
    try:
        payload = await request.json()
        # JSON can spell a lone surrogate. One stored in a user made every later
        # listing fail, because no answer can be encoded with it.
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — malformed JSON body
        detail = client_error_text(exc, where="SCIM request", message="Malformed JSON body")
        raise _ScimError(400, detail, "invalidSyntax") from exc
    return payload


# ---------------------------------------------------------------------------
# Wire → stored-subset parsing (PII minimization: drop, don't reject)
# ---------------------------------------------------------------------------


def _spellings(*names: str, urn: str | None = None) -> dict[str, str]:
    """Every accepted name in lower case → the schema's. With *urn*, the full names too:
    ``urn:ietf:params:scim:schemas:core:2.0:User:active`` is ``active`` (RFC 7644 §3.10)."""
    prefixes = [""] if urn is None else ["", f"{urn}:"]
    return {f"{prefix}{name}".lower(): name for prefix in prefixes for name in names}


_USER_ATTRIBUTES = _spellings(
    "schemas", "userName", "active", "externalId", "displayName", "emails", urn=USER_URN
)
_EMAIL_ATTRIBUTES = _spellings("value", "primary")
_PATCHABLE_ATTRIBUTES = _spellings("active", "displayName", "externalId", urn=USER_URN)
_GROUP_ATTRIBUTES = _spellings(
    "schemas", "displayName", "externalId", "members", urn=GROUP_URN
)


def _in_schema_case(payload: dict[str, Any], attributes: dict[str, str]) -> dict[str, Any]:
    """*payload* with its attribute names as the schema spells them.

    RFC 7643 §2.1 ignores their letter case, and a name that is not known is dropped: an
    unread ``Active: false`` would create an active user, and an unread ``Members`` in a
    ``PUT`` would revoke the role of the whole group. One given in two spellings is refused,
    because which of them counts would be a guess.
    """
    read: dict[str, Any] = {}
    for key, value in payload.items():
        name = attributes.get(key.lower(), key)
        if name in read:
            raise _ScimError(400, f"{name!r} is given in more than one spelling", "invalidSyntax")
        read[name] = value
    return read


def _names_below(payload: dict[str, Any], urn: str) -> list[str]:
    """The keys of the object that *payload* has below the schema name *urn*, if any."""
    return [
        name
        for key, value in payload.items()
        if key.strip().lower() == urn.lower() and isinstance(value, dict)
        for name in value
    ]


def _refuse_nested(payload: dict[str, Any], attributes: dict[str, str], urn: str) -> None:
    """400 when a stored attribute is in an object below the resource's own schema name.

    Only an extension is written that way (RFC 7643 §3.3). It would be dropped, and with it
    an ``active: false`` or the members of the group.
    """
    for name in _names_below(payload, urn):
        if name.lower() in attributes:
            raise _ScimError(
                400, f"{name!r} is below {urn!r}: write it at the top level", "invalidSyntax"
            )


def _refuse_misspelt(payload: dict[str, Any], name: str, form: str, urn: str) -> None:
    """400 when *name* is absent and an unknown key ends in it (``groupMembers``, ``"active "``),
    also one in an object below the resource's own schema name.

    Dropping such a key would empty the group, or make the user active, and answer 2xx. The
    text asks for *name* and its *form*, not for a new name: ``inactive: true`` renamed to
    ``active`` is the opposite.
    """
    if name in payload:
        return
    for key in (*payload, *_names_below(payload, urn)):
        if key.strip().lower().endswith(name):
            raise _ScimError(
                400,
                f"unknown attribute {key[:64]!r}, and {name!r} is missing: "
                f"send {name!r} as {form}",
                "invalidSyntax",
            )


def _parse_user_payload(payload: Any, *, absent_active: bool | None = True) -> dict[str, Any]:
    """Extract the stored SCIM User subset from an inbound wire payload.

    Attributes outside the stored subset (enterprise extension, addresses,
    phoneNumbers, ...) are dropped, not rejected — per the spec, PII
    minimization is enforced at the storage layer while the wire stays
    SCIM-conformant. The exceptions are names that could mean ``active``:
    :func:`_refuse_nested` and :func:`_refuse_misspelt`.
    """
    if not isinstance(payload, dict):
        raise _ScimError(400, "Request body must be a SCIM User object", "invalidSyntax")
    payload = _in_schema_case(payload, _USER_ATTRIBUTES)
    _refuse_nested(payload, _USER_ATTRIBUTES, USER_URN)
    _refuse_misspelt(payload, "active", "true or false", USER_URN)
    schemas = payload.get("schemas")
    if not isinstance(schemas, list) or USER_URN not in schemas:
        raise _ScimError(
            400, f"schemas must contain {USER_URN!r}", "invalidValue"
        )
    user_name = payload.get("userName")
    if not isinstance(user_name, str) or not user_name:
        raise _ScimError(400, "userName is required", "invalidValue")
    active = _coerce_active(payload["active"]) if "active" in payload else absent_active

    external_id = payload.get("externalId")
    if external_id is not None and not isinstance(external_id, str):
        raise _ScimError(400, "externalId must be a string", "invalidValue")
    display_name = payload.get("displayName")
    if display_name is not None and not isinstance(display_name, str):
        raise _ScimError(400, "displayName must be a string", "invalidValue")

    emails: list[dict[str, Any]] = []
    raw_emails = payload.get("emails")
    if raw_emails is not None:
        if not isinstance(raw_emails, list):
            raise _ScimError(400, "emails must be an array", "invalidValue")
        for entry in raw_emails:
            if not isinstance(entry, dict):
                raise _ScimError(400, "emails entries must be objects", "invalidValue")
            entry = _in_schema_case(entry, _EMAIL_ATTRIBUTES)
            kept: dict[str, Any] = {k: entry[k] for k in ("value", "primary") if k in entry}
            if kept:
                emails.append(kept)

    return {
        "user_name": user_name,
        "active": active,
        "external_id": external_id,
        "display_name": display_name,
        "emails": emails,
    }


def _refuse_bad_name(name: str, attribute: str) -> None:
    """400 for a new name that shows nothing, or holds a character that hides or reorders text.

    Never where the request takes access away, and not for a stored name from an earlier
    version: a person removed in the identity provider would keep the role.
    """
    if problem := name_problem(name):
        raise _ScimError(400, f"{attribute} {problem}", "invalidValue")


def _refuse_new_user_name(name: str) -> None:
    """400 for a name that :func:`_refuse_bad_name` refuses, or one with spaces around it.

    ``"bob "`` would be a second account next to ``bob``. It is not trimmed: the name is
    compared with the subject of tokens as it is, so another one than was sent would be
    blocked or let through.
    """
    _refuse_bad_name(name, "userName")
    if name != name.strip():
        raise _ScimError(400, "userName must not start or end with a space", "invalidValue")


def _user_resource(user: ScimUser) -> dict[str, Any]:
    """Serialize a stored user as an RFC 7643 User resource."""
    resource: dict[str, Any] = {
        "schemas": [USER_URN],
        "id": user.id,
        "userName": user.user_name,
        "active": user.active,
        "meta": {
            "resourceType": "User",
            "created": user.created,
            "lastModified": user.last_modified,
            "location": f"/scim/v2/Users/{user.id}",
        },
    }
    if user.external_id is not None:
        resource["externalId"] = user.external_id
    if user.display_name is not None:
        resource["displayName"] = user.display_name
    if user.emails:
        resource["emails"] = user.emails
    return resource


# ---------------------------------------------------------------------------
# De-provisioning (ADR-0139 D4) — honest role revocation, last-admin guarded
# ---------------------------------------------------------------------------


def _oidc_configured(request: Request) -> bool:
    """The serving app's OIDC state -- the ADR-0060 guard input (L15)."""
    config: ServerConfig = request.app.state.config
    return config.oidc.enabled


def _revoke_all_roles(
    user_name: str, actor: str, *, oidc_configured: bool, db_path: Path | None
) -> tuple[list[str], list[str]]:
    """Revoke every role assignment for *user_name*.

    Returns ``(roles_before, roles_after)``. Revokes ``admin`` first so the
    ADR-0060 last-admin lockout guard fires *before* any mutation — a refused
    deprovision leaves the role assignments untouched.
    """
    roles_before = sorted(rbac_store.get_roles(user_name, db_path=db_path))
    ordered = sorted(roles_before, key=lambda r: (r != "admin", r))
    for role in ordered:
        try:
            revoked = rbac_store.revoke_role(
                user_name, role, oidc_configured=oidc_configured, db_path=db_path
            )
        except LastAdminError as exc:
            raise _ScimError(409, str(exc), "mutability") from exc
        if revoked:
            chained("role.revoke", actor=actor, resource_id=user_name, details={"role": role})
    return roles_before, sorted(rbac_store.get_roles(user_name, db_path=db_path))


def _refuse_lockout(
    request: Request,
    *,
    user_id: str | None,
    user_name: str,
    external_id: str | None,
    after: Literal["active", "inactive", "deleted"],
    db_path: Path | None,
) -> None:
    """409 before anything changes, when the change would leave no admin in force."""
    if _oidc_configured(request):
        return  # ADR-0060: an IdP is an admin path
    subject = scim_store.admin_locked_out_by(
        user_id=user_id,
        user_name=user_name,
        external_id=external_id,
        after=after,
        db_path=db_path,
    )
    if subject is not None:
        raise _ScimError(
            409,
            f"refusing to lock out the last admin, {subject!r}: no other active admin "
            "assignment remains and no OIDC issuer is configured",
            "mutability",
        )


def _block_refused_name(
    request: Request, name: str, actor: str, *, external_id: str | None, db_path: Path | None
) -> None:
    """De-provision *name*, which no user may be created under, before the create is refused.

    A token or an API key can carry it, so refusing alone would keep access that the
    identity provider takes away. No User is stored.
    """
    _refuse_lockout(
        request,
        user_id=None,
        user_name=name,
        external_id=external_id,
        after="deleted",
        db_path=db_path,
    )
    roles_before, roles_after = _revoke_all_roles(
        name, actor, oidc_configured=_oidc_configured(request), db_path=db_path
    )
    _remove_memberships(name, actor, db_path=db_path)
    scim_store.block_user_name(name, external_id=external_id, db_path=db_path)
    scim_store.append_audit_event(
        actor=actor,
        operation="user.deactivate",
        resource_type="User",
        subject=name,
        roles_before=roles_before,
        roles_after=roles_after,
        db_path=db_path,
    )


def _remove_memberships(user_name: str, actor: str, *, db_path: Path | None) -> None:
    """Revoke the subject's workspace and org bindings, one audit record each.

    Run after :func:`_revoke_all_roles`, so a de-provision the last-admin guard
    refuses changes nothing. Reactivation does not restore them.
    """
    for row in workspace_store.remove_principal_memberships(user_name, db_path=db_path):
        audit.append(
            action="revoke_membership",
            args={
                "principal": user_name,
                "scope_type": row["scope_type"],
                "scope_id": row["scope_id"],
                "role": row["role"],
            },
            cli_equivalent="n/a (SCIM de-provisioning, ADR-0139)",
            actor_token_fp=actor,
        )
        chained(
            "membership.revoke",
            actor=actor,
            resource_id=user_name,
            details={key: row[key] for key in ("scope_type", "scope_id", "role")},
        )


def _get_user_or_404(
    user_id: str, *, need_emails: bool = True, db_path: Path | None
) -> ScimUser:
    user = scim_store.get_user(user_id, need_emails=need_emails, db_path=db_path)
    if user is None:
        raise _ScimError(404, f"User {user_id} not found", "invalidValue")
    return user


# ---------------------------------------------------------------------------
# Discovery endpoints (RFC 7644 §4)
# ---------------------------------------------------------------------------


@router.get(
    "/ServiceProviderConfig", responses=_answers(200, ScimServiceProviderConfig)
)
async def service_provider_config(_actor: _Actor) -> JSONResponse:
    return _scim_response(
        {
            "schemas": [
                "urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"
            ],
            "documentationUri": "https://github.com/MSKazemi/novafabric",
            "patch": {"supported": True},
            "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
            "filter": {"supported": True, "maxResults": MAX_PAGE_SIZE},
            "changePassword": {"supported": False},
            "sort": {"supported": False},
            "etag": {"supported": False},
            "authenticationSchemes": [
                {
                    "type": "oauthbearertoken",
                    "name": "Provisioning bearer token",
                    "description": (
                        "Dedicated provisioning-scoped bearer token"
                        " (NOVAFABRIC_SCIM_TOKEN); grants no /v0/ access."
                    ),
                }
            ],
            "meta": {
                "resourceType": "ServiceProviderConfig",
                "location": "/scim/v2/ServiceProviderConfig",
            },
        }
    )


@router.get("/ResourceTypes", responses=_answers(200, ScimResourceTypeList))
async def resource_types(_actor: _Actor) -> JSONResponse:
    return _scim_response(
        {
            "schemas": [LIST_RESPONSE_URN],
            "totalResults": 1,
            "startIndex": 1,
            "itemsPerPage": 1,
            "Resources": [
                {
                    "schemas": [
                        "urn:ietf:params:scim:schemas:core:2.0:ResourceType"
                    ],
                    "id": "User",
                    "name": "User",
                    "endpoint": "/Users",
                    "schema": USER_URN,
                    "meta": {
                        "resourceType": "ResourceType",
                        "location": "/scim/v2/ResourceTypes/User",
                    },
                }
            ],
        }
    )


@router.get("/Schemas", responses=_answers(200, ScimSchemaList))
async def schemas(_actor: _Actor) -> JSONResponse:
    return _scim_response(
        {
            "schemas": [LIST_RESPONSE_URN],
            "totalResults": 1,
            "startIndex": 1,
            "itemsPerPage": 1,
            "Resources": [
                {
                    "id": USER_URN,
                    "name": "User",
                    "description": (
                        "NovaFabric stored User subset (PII-minimal):"
                        " userName, active, externalId, displayName, emails."
                    ),
                    "attributes": [
                        {"name": "userName", "type": "string", "required": True,
                         "uniqueness": "server"},
                        {"name": "active", "type": "boolean", "required": False},
                        {"name": "externalId", "type": "string", "required": False},
                        {"name": "displayName", "type": "string", "required": False},
                        {"name": "emails", "type": "complex", "multiValued": True,
                         "required": False},
                    ],
                    "meta": {
                        "resourceType": "Schema",
                        "location": f"/scim/v2/Schemas/{USER_URN}",
                    },
                }
            ],
        }
    )


# ---------------------------------------------------------------------------
# List queries (RFC 7644 §3.4.2)
# ---------------------------------------------------------------------------


def _list_filter(request: Request, attributes: tuple[str, ...]) -> tuple[str, str | bool] | None:
    """The ``attr eq value`` filter of a list request, on one of *attributes*."""
    raw_filter = request.query_params.get("filter")
    if raw_filter is None:
        return None
    match = _FILTER_RE.match(raw_filter)
    if match is None or match.group("attr") not in attributes:
        raise _ScimError(
            400,
            f"Unsupported filter; v0 supports 'eq' on {', '.join(attributes)}",
            "invalidFilter",
        )
    raw_value = match.group("value")
    value = raw_value == "true" if raw_value in ("true", "false") else raw_value[1:-1]
    return match.group("attr"), value


def _list_page(request: Request) -> tuple[int, int]:
    """``(startIndex, count)`` of a list request (RFC 7644 §3.4.2.4).

    A ``startIndex`` below 1 is 1, a negative ``count`` is 0 (no resources, only
    ``totalResults``) and one over :data:`MAX_PAGE_SIZE`, or absent, is that size.
    """
    params = request.query_params
    try:
        start_index = int(params.get("startIndex", "1"))
        count = int(params.get("count", MAX_PAGE_SIZE))
    except ValueError as exc:
        raise _ScimError(
            400, "startIndex and count must be integers", "invalidValue"
        ) from exc
    return min(max(start_index, 1), _MAX_START_INDEX), min(max(count, 0), MAX_PAGE_SIZE)


def _list_response(
    total: int, start_index: int, resources: list[dict[str, Any]]
) -> JSONResponse:
    return _scim_response(
        {
            "schemas": [LIST_RESPONSE_URN],
            "totalResults": total,
            "startIndex": start_index,
            "itemsPerPage": len(resources),
            "Resources": resources,
        }
    )


# ---------------------------------------------------------------------------
# Users resource (RFC 7644 §3.3–3.6)
# ---------------------------------------------------------------------------


@router.post(
    "/Users", responses=_creates(ScimUserResource), openapi_extra=_takes(ScimUserRequest)
)
@audited("user.create", logs=("provisioning",))
async def create_user(request: Request, actor: _Actor, db_path: DbPath) -> JSONResponse:
    payload = await _json_body(request)
    fields = _parse_user_payload(payload)
    name = fields["user_name"]
    roles_before = roles_after = sorted(rbac_store.get_roles(name, db_path=db_path))
    taken, _ = scim_store.list_users(
        filter_attr="userName", filter_value=name, count=0, db_path=db_path
    )
    if not taken:  # a stored one is a 409, whatever it looks like
        try:
            _refuse_new_user_name(name)
        except _ScimError:
            if not fields["active"]:
                _block_refused_name(
                    request, name, actor, external_id=fields["external_id"], db_path=db_path
                )
            raise
    if not fields["active"] and not taken:
        # The new row refuses the credentials of this subject, who can have roles already:
        # a de-provisioning like any other, so the last-admin guard comes first.
        _refuse_lockout(
            request,
            user_id=None,
            user_name=name,
            external_id=fields["external_id"],
            after="inactive",
            db_path=db_path,
        )
        roles_before, roles_after = _revoke_all_roles(
            name, actor, oidc_configured=_oidc_configured(request), db_path=db_path
        )
        _remove_memberships(name, actor, db_path=db_path)
    try:
        user = scim_store.create_user(
            name,
            active=fields["active"],
            external_id=fields["external_id"],
            display_name=fields["display_name"],
            emails=fields["emails"],
            db_path=db_path,
        )
    except DuplicateUserNameError as exc:
        raise _ScimError(409, str(exc), "uniqueness") from exc
    scim_store.append_audit_event(
        actor=actor,
        operation="user.create",
        resource_type="User",
        subject=user.user_name,
        roles_before=roles_before,
        roles_after=roles_after,
        db_path=db_path,
    )
    return _scim_response(_user_resource(user), status_code=201)


@router.get(
    "/Users",
    responses=_answers(200, ScimUserList, 400, 422),
    openapi_extra=_list_parameters(scim_store.FILTERABLE_ATTRIBUTES),
)
async def list_users(request: Request, _actor: _Actor, db_path: DbPath) -> JSONResponse:
    where = _list_filter(request, scim_store.FILTERABLE_ATTRIBUTES)
    if where is not None and where[0] == "active" and not isinstance(where[1], bool):
        raise _ScimError(400, "active filter value must be true or false", "invalidFilter")
    start_index, count = _list_page(request)
    total, users = scim_store.list_users(
        filter_attr=where[0] if where else None,
        filter_value=where[1] if where else None,
        start_index=start_index,
        count=count,
        db_path=db_path,
    )
    return _list_response(total, start_index, [_user_resource(u) for u in users])


@router.get("/Users/{user_id}", responses=_answers(200, ScimUserResource, 404, 422))
async def get_user(user_id: str, _actor: _Actor, db_path: DbPath) -> JSONResponse:
    return _scim_response(_user_resource(_get_user_or_404(user_id, db_path=db_path)))


def _coerce_active(value: Any) -> bool:
    """An `active` value as a bool: Entra ID sends the text "True" or "False" in a PATCH."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise _ScimError(400, "active must be a boolean", "invalidValue")


def _parse_patch_operations(payload: Any) -> dict[str, Any]:
    """Reduce a PatchOp body to the supported change set.

    v0 supports add/replace on ``active``, ``displayName`` and ``externalId``
    — including the no-path Entra ID dialect (``value`` object). Anything
    else is rejected with 400 rather than silently ignored.
    """
    if not isinstance(payload, dict):
        raise _ScimError(400, "Request body must be a PatchOp object", "invalidSyntax")
    schemas = payload.get("schemas")
    if not isinstance(schemas, list) or PATCH_OP_URN not in schemas:
        raise _ScimError(400, f"schemas must contain {PATCH_OP_URN!r}", "invalidValue")
    operations = payload.get("Operations")
    if not isinstance(operations, list) or not operations:
        raise _ScimError(400, "Operations must be a non-empty array", "invalidValue")

    changes: dict[str, Any] = {}
    for op in operations:
        if not isinstance(op, dict):
            raise _ScimError(400, "Each Operation must be an object", "invalidSyntax")
        op_name = str(op.get("op", "")).lower()
        if op_name not in ("add", "replace"):
            raise _ScimError(
                400, f"Unsupported PATCH op {op.get('op')!r}", "invalidValue"
            )
        path = op.get("path")
        value = op.get("value")
        if path is None:
            if not isinstance(value, dict):
                raise _ScimError(
                    400, "PATCH without path requires an object value", "invalidValue"
                )
            for key, val in _in_schema_case(value, _PATCHABLE_ATTRIBUTES).items():
                if key.lower() not in _PATCHABLE_ATTRIBUTES:
                    raise _ScimError(
                        400, f"Unsupported PATCH attribute {key!r}", "invalidPath"
                    )
                changes[key] = val
        else:
            name = _PATCHABLE_ATTRIBUTES.get(path.lower()) if isinstance(path, str) else None
            if name is None:
                raise _ScimError(400, f"Unsupported PATCH path {path!r}", "invalidPath")
            changes[name] = value

    if "active" in changes:
        changes["active"] = _coerce_active(changes["active"])
    for key in ("displayName", "externalId"):
        if key in changes and not isinstance(changes[key], str):
            raise _ScimError(400, f"{key} must be a string", "invalidValue")
    return changes


@router.patch(
    "/Users/{user_id}",
    responses=_answers(200, ScimUserResource, 400, 404, 409),
    openapi_extra=_takes(ScimPatchRequest),
)
@audited("user.update", logs=("provisioning",))
async def patch_user(
    user_id: str, request: Request, actor: _Actor, db_path: DbPath
) -> JSONResponse:
    payload = await _json_body(request)
    # Read after the body: while it arrives, another request can change the user.
    user = _get_user_or_404(user_id, need_emails=False, db_path=db_path)
    changes = _parse_patch_operations(payload)

    store_changes: dict[str, Any] = {}
    if "active" in changes:
        store_changes["active"] = changes["active"]
    if "displayName" in changes:
        store_changes["display_name"] = changes["displayName"]
    if "externalId" in changes:
        store_changes["external_id"] = changes["externalId"]
    return _change_user(request, user, store_changes, actor, db_path=db_path)


@router.put(
    "/Users/{user_id}",
    responses=_answers(200, ScimUserResource, 400, 404, 409),
    openapi_extra=_takes(ScimUserReplacement),
)
@audited("user.update", logs=("provisioning",))
async def put_user(
    user_id: str, request: Request, actor: _Actor, db_path: DbPath
) -> JSONResponse:
    """Replace a user (RFC 7644, section 3.5.1).

    `externalId`, `displayName` and `emails` are cleared when they are absent. `active: false`
    de-provisions the user as a `PATCH` does; without `active` the user stays as it is. The
    `userName` cannot change: another one is a 400, except with `active: false`, which counts
    and keeps the stored name. Upper and lower case in it are the same.
    """
    payload = await _json_body(request)
    # Read after the body: while it arrives, another request can change the user.
    user = _get_user_or_404(user_id, need_emails=False, db_path=db_path)
    # RFC 7644 lets the server choose what an absent attribute becomes. True would give an
    # inactive user access again. It is not written at all, so that a deactivation that
    # arrives at the same time stays.
    fields = _parse_user_payload(payload, absent_active=None)
    if fields["active"] is None:
        del fields["active"]
    named = fields.pop("user_name")
    # The name is the subject of roles, tokens and keys, so a 200 would say that they moved.
    # An IdP that renamed the user sends the new name for good: its deactivation must count.
    renamed = named.casefold() != user.user_name.casefold()
    if renamed and fields.get("active") is not False:
        raise _ScimError(
            400,
            "userName cannot be changed: deactivate this user and create one with the new name",
            "mutability",
        )
    return _change_user(request, user, fields, actor, db_path=db_path)


def _change_user(
    request: Request,
    user: ScimUser,
    changes: dict[str, Any],
    actor: str,
    *,
    db_path: Path | None,
) -> JSONResponse:
    """Store *changes* (by column); ``active`` revokes or restores the roles of *user*.

    ``active: false`` revokes for a user who is already inactive too: a role can have been
    given since. No ``await`` between the caller's read of *user* and the write.
    """
    reactivating = changes.get("active") is True and not user.active
    operation = "user.update"
    if "active" in changes or "external_id" in changes:
        _refuse_lockout(
            request,
            user_id=user.id,
            user_name=user.user_name,
            external_id=changes.get("external_id", user.external_id),
            after="active" if changes.get("active", user.active) else "inactive",
            db_path=db_path,
        )
    if changes.get("active") is False:
        # Revoke first: if the last-admin guard refuses, nothing has mutated
        # (neither role assignments nor the stored user).
        roles_before, roles_after = _revoke_all_roles(
            user.user_name, actor, oidc_configured=_oidc_configured(request), db_path=db_path
        )
        _remove_memberships(user.user_name, actor, db_path=db_path)
        if user.active or roles_before:
            operation = "user.deactivate"
    else:
        roles_before = sorted(rbac_store.get_roles(user.user_name, db_path=db_path))
        roles_after = roles_before

    updated = scim_store.update_user(user.id, changes=changes, db_path=db_path)
    if updated is None:  # pragma: no cover — row deleted between read and write
        raise _ScimError(404, f"User {user.id} not found", "invalidValue")
    if reactivating:
        # Group memberships granted nothing while inactive; restore them now.
        _reconcile_member(request, user.id, actor, db_path=db_path)
        roles_after = sorted(rbac_store.get_roles(updated.user_name, db_path=db_path))

    scim_store.append_audit_event(
        actor=actor,
        operation=operation,
        resource_type="User",
        subject=updated.user_name,
        roles_before=roles_before,
        roles_after=roles_after,
        db_path=db_path,
    )
    return _scim_response(_user_resource(updated))


@router.delete("/Users/{user_id}", status_code=204, responses=_answers(204, None, 404, 409))
@audited("user.delete", logs=("provisioning",))
async def delete_user(user_id: str, request: Request, actor: _Actor, db_path: DbPath) -> Response:
    user = _get_user_or_404(user_id, need_emails=False, db_path=db_path)
    # De-provision before deleting: the last-admin guard can still refuse,
    # in which case the user row is untouched.
    _refuse_lockout(
        request,
        user_id=user.id,
        user_name=user.user_name,
        external_id=user.external_id,
        after="deleted",
        db_path=db_path,
    )
    roles_before, roles_after = _revoke_all_roles(
        user.user_name, actor, oidc_configured=_oidc_configured(request), db_path=db_path
    )
    _remove_memberships(user.user_name, actor, db_path=db_path)
    # The store writes a tombstone in the same transaction as the deletion:
    # without it nothing would match the subject any more, and its offline
    # tokens and API keys (which carry their own roles) would keep working.
    scim_store.delete_user(user_id, db_path=db_path)
    scim_store.append_audit_event(
        actor=actor,
        operation="user.delete",
        resource_type="User",
        subject=user.user_name,
        roles_before=roles_before,
        roles_after=roles_after,
        db_path=db_path,
    )
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Groups (ADR-0139 D3 / ADR-0190) — group→role mapping wired to RBAC
# ---------------------------------------------------------------------------

# RFC 7644 §3.5.2 remove path: members[value eq "<id>"]
_MEMBER_PATH_RE = re.compile(r'^members\[value eq "(?P<value>[^"]+)"\]\Z')


def _member_ids(value: Any) -> list[str]:
    """The member ids of one PATCH operation's ``value``: a list of members, or one member.

    An entry that names nobody is refused, not skipped: a 200 would tell the identity
    provider that the change was made.
    """
    entries = [value] if isinstance(value, dict) else value
    if not isinstance(entries, list):
        raise _ScimError(400, "members must be an array", "invalidValue")
    ids: list[str] = []
    for entry in entries:
        uid = entry.get("value") if isinstance(entry, dict) else None
        if not isinstance(uid, str):
            raise _ScimError(400, "each member must be an object with a 'value'", "invalidValue")
        ids.append(uid)
    return ids


def _parse_group_payload(payload: Any) -> dict[str, Any]:
    """The stored fields of a Group body. The caller decides about an empty displayName."""
    if not isinstance(payload, dict):
        raise _ScimError(400, "Request body must be a SCIM Group object", "invalidSyntax")
    payload = _in_schema_case(payload, _GROUP_ATTRIBUTES)
    _refuse_nested(payload, _GROUP_ATTRIBUTES, GROUP_URN)
    _refuse_misspelt(payload, "members", "an array", GROUP_URN)
    schemas = payload.get("schemas")
    if not isinstance(schemas, list) or GROUP_URN not in schemas:
        raise _ScimError(400, f"schemas must contain {GROUP_URN!r}", "invalidValue")
    display_name = payload.get("displayName")
    if not isinstance(display_name, str):
        raise _ScimError(400, _NO_GROUP_NAME, "invalidValue")
    external_id = payload.get("externalId")
    if external_id is not None and not isinstance(external_id, str):
        raise _ScimError(400, "externalId must be a string", "invalidValue")
    member_ids: list[str] = []
    raw_members = payload.get("members")
    if raw_members is not None:
        if not isinstance(raw_members, list):
            raise _ScimError(400, "members must be an array", "invalidValue")
        for entry in raw_members:
            if not isinstance(entry, dict) or not isinstance(entry.get("value"), str):
                raise _ScimError(400, "each member needs a string 'value'", "invalidValue")
            member_ids.append(entry["value"])
    return {"display_name": display_name, "external_id": external_id, "member_ids": member_ids}


_NO_GROUP_NAME = "displayName is required"


def _hold_group_size(members: int) -> None:
    if members > MAX_GROUP_MEMBERS:
        raise _ScimError(
            413,
            f"a group has at most {MAX_GROUP_MEMBERS:,} members and this change would make it "
            f"{members:,}; nothing was changed. Split the group: several groups can be mapped "
            "to one role",
        )


def _record_group(actor: str, operation: str, group_id: str, *, db_path: Path | None) -> None:
    """The provisioning-log record of one group change.

    A role that the change gives or takes has its own record, by member.
    """
    scim_store.append_audit_event(
        actor=actor,
        operation=operation,
        resource_type="Group",
        subject=group_id,
        roles_before=[],
        roles_after=[],
        db_path=db_path,
    )


def _group_resource(group: scim_store.ScimGroup) -> dict[str, Any]:
    resource: dict[str, Any] = {
        "schemas": [GROUP_URN],
        "id": group.id,
        "displayName": group.display_name,
        "members": [{"value": uid} for uid in group.members],
        "meta": {
            "resourceType": "Group",
            "created": group.created,
            "lastModified": group.last_modified,
            "location": f"/scim/v2/Groups/{group.id}",
        },
    }
    if group.external_id is not None:
        resource["externalId"] = group.external_id
    return resource


def _reconcile_member(
    request: Request,
    user_id: str,
    actor: str,
    *,
    db_path: Path | None,
    revoke_for: list[str] | None = None,
) -> None:
    """Recompute and apply the RBAC roles a SCIM member should have from all groups.

    An inactive user should have none: de-provisioning (``active: false``) revoked
    them, and a later group change — an IdP re-sync, a PUT replacing the member
    list, a disabled user provisioned straight into a mapped group — must not hand
    them back (review server-03). Reactivation re-derives them (``patch_user``).
    Unknown member ids are ignored (SCIM allows references the server doesn't hold).
    A LastAdminError from the reconcile surfaces as a SCIM 409. Group routes refuse
    such a change before mutating (:func:`_refuse_stranding_the_last_admin`), so
    this is the backstop for a concurrent change.

    *revoke_for* is the group displayNames the member is about to have: only the
    roles those names do not give are revoked, and nothing is granted.
    """
    user = scim_store.get_user(user_id, need_emails=False, db_path=db_path)
    if user is None:
        return
    config: ServerConfig = request.app.state.config
    from novafabric.server.scim_group_mapping import resolve_roles

    desired: set[str] = set()
    if user.active:
        display_names = (
            scim_store.group_display_names_for_user(user_id, db_path=db_path)
            if revoke_for is None
            else revoke_for
        )
        desired = resolve_roles(display_names, config.scim.role_mapping())
    before = set(rbac_store.get_roles(user.user_name, db_path=db_path))
    try:
        scim_store.reconcile_subject_roles(
            user.user_name,
            desired,
            actor,
            oidc_configured=config.oidc.enabled,
            grant=revoke_for is None,
            db_path=db_path,
        )
    except rbac_store.LastAdminError as exc:
        raise _ScimError(409, str(exc), "mutability") from exc
    finally:
        # What changed in the role table, also when a later change was refused.
        after = set(rbac_store.get_roles(user.user_name, db_path=db_path))
        for event, roles in (("role.assign", after - before), ("role.revoke", before - after)):
            for role in sorted(roles):
                chained(event, actor=actor, resource_id=user.user_name, details={"role": role})


def _names_after(
    user_id: str, group_id: str, display_name: str | None, *, db_path: Path | None
) -> list[str]:
    """*user_id*'s group displayNames once *group_id* is named *display_name*.

    ``display_name=None`` means the user is no longer in that group.
    """
    names = [
        name for gid, name in scim_store.groups_for_user(user_id, db_path=db_path)
        if gid != group_id
    ]
    if display_name is not None:
        names.append(display_name)
    return names


def _refuse_stranding_the_last_admin(
    request: Request, after: dict[str, list[str]], *, db_path: Path | None
) -> None:
    """409 before any mutation when the change would revoke the last admin (server-20)."""
    config: ServerConfig = request.app.state.config
    subject = scim_store.last_admin_stranded(
        after, config.scim.role_mapping(), oidc_configured=config.oidc.enabled, db_path=db_path
    )
    if subject is not None:
        raise _ScimError(
            409,
            f"refusing the group change: it would revoke the last admin role, from "
            f"{subject!r}, and no other active admin assignment remains and no OIDC issuer "
            "is configured",
            "mutability",
        )


def _revoke_before_saving(
    request: Request, after: dict[str, list[str]], actor: str, *, db_path: Path | None
) -> None:
    """Revoke the roles a group change takes away, before the change is saved.

    A retry finds the members a change removed by reading the saved group. So
    while that group still lists them, a request that fails can be sent again; were
    the removal saved first, the retry would not see them and they would keep the role.
    """
    for user_id, names in after.items():
        _reconcile_member(request, user_id, actor, revoke_for=names, db_path=db_path)


@router.post(
    "/Groups", responses=_creates(ScimGroupResource, 413), openapi_extra=_takes(ScimGroupRequest)
)
@audited("group.create", logs=("provisioning",))
async def create_group(request: Request, actor: _Actor, db_path: DbPath) -> JSONResponse:
    payload = await _json_body(request)
    fields = _parse_group_payload(payload)
    if not fields["display_name"]:
        raise _ScimError(400, _NO_GROUP_NAME, "invalidValue")
    _refuse_bad_name(fields["display_name"], "displayName")
    _hold_group_size(len(set(fields["member_ids"])))
    group = scim_store.create_group(
        fields["display_name"],
        external_id=fields["external_id"],
        member_ids=fields["member_ids"],
        db_path=db_path,
    )
    _record_group(actor, "group.create", group.id, db_path=db_path)
    for uid in fields["member_ids"]:
        _reconcile_member(request, uid, actor, db_path=db_path)
    return _scim_response(_group_resource(group), status_code=201)


@router.get(
    "/Groups",
    responses=_answers(200, ScimGroupList, 400),
    openapi_extra=_list_parameters(scim_store.GROUP_FILTERABLE_ATTRIBUTES),
)
async def list_groups(request: Request, _actor: _Actor, db_path: DbPath) -> JSONResponse:
    """One page of groups, by displayName.

    A page may hold fewer than ``count`` groups (:data:`MAX_PAGE_MEMBERS`): the next
    one starts at ``startIndex`` + ``itemsPerPage``.
    """
    where = _list_filter(request, scim_store.GROUP_FILTERABLE_ATTRIBUTES)
    start_index, count = _list_page(request)
    total, groups = scim_store.list_groups(
        where=where,
        start_index=start_index,
        count=count,
        max_members=MAX_PAGE_MEMBERS,
        db_path=db_path,
    )
    return _list_response(total, start_index, [_group_resource(g) for g in groups])


@router.get("/Groups/{group_id}", responses=_answers(200, ScimGroupResource, 404))
async def get_group(group_id: str, _actor: _Actor, db_path: DbPath) -> JSONResponse:
    group = scim_store.get_group(group_id, db_path=db_path)
    if group is None:
        raise _ScimError(404, f"Group {group_id} not found", "invalidValue")
    return _scim_response(_group_resource(group))


@router.patch(
    "/Groups/{group_id}",
    responses=_answers(200, ScimGroupResource, 400, 404, 409, 413),
    openapi_extra=_takes(ScimPatchRequest),
)
@audited("group.update", logs=("provisioning",))
async def patch_group(
    group_id: str, request: Request, actor: _Actor, db_path: DbPath
) -> JSONResponse:
    payload = await _json_body(request)
    # Read after the body: while it arrives, another request can change the group.
    group = scim_store.get_group(group_id, db_path=db_path)
    if group is None:
        raise _ScimError(404, f"Group {group_id} not found", "invalidValue")
    named = payload.get("schemas") if isinstance(payload, dict) else None
    if not isinstance(named, list) or PATCH_OP_URN not in named:
        raise _ScimError(400, f"schemas must contain {PATCH_OP_URN!r}", "invalidValue")
    operations = payload.get("Operations")
    if not isinstance(operations, list) or not operations:
        raise _ScimError(400, "Operations must be a non-empty array", "invalidValue")

    # Parse every operation before applying any, so a malformed one, or a
    # refusal below, leaves the group unchanged.
    changes: list[tuple[str, str]] = []  # (verb, member id), in request order
    final = set(group.members)
    for op in operations:
        if not isinstance(op, dict):
            raise _ScimError(400, "each Operation must be an object", "invalidSyntax")
        verb = str(op.get("op", "")).lower()
        path = op.get("path")
        if verb == "add" and path == "members":
            added = _member_ids(op.get("value"))  # RFC 7644 §3.5.2.1 requires one
            changes.extend(("add", uid) for uid in added)
            final.update(added)
        elif verb == "remove" and path == "members":
            # Entra ID names the members in ``value``; without one, RFC 7644 §3.5.2.2
            # removes them all, those added earlier in this request included. A null
            # ``value`` is refused: it can be a client's bug, and would revoke every role.
            # So is another key in its place, such as ``Value``.
            unknown = sorted(op.keys() - {"op", "path", "value"})
            if "value" in op:
                removed = _member_ids(op["value"])
            elif unknown:
                raise _ScimError(
                    400,
                    f"remove of members without a 'value' has the unknown key {unknown[0][:64]!r}",
                    "invalidSyntax",
                )
            else:
                removed = sorted(final)
            changes.extend(("remove", uid) for uid in removed)
            final.difference_update(removed)
        elif verb == "remove" and isinstance(path, str):
            match = _MEMBER_PATH_RE.match(path)
            if match is None:
                raise _ScimError(400, f"unsupported patch path {path!r}", "invalidPath")
            changes.append(("remove", match.group("value")))
            final.discard(match.group("value"))
        else:
            raise _ScimError(400, f"unsupported patch op {verb!r}", "invalidValue")

    if len(final) > len(group.members):
        _hold_group_size(len(final))
    affected = list(dict.fromkeys(uid for _, uid in changes))
    after = {
        uid: _names_after(
            uid, group_id, group.display_name if uid in final else None, db_path=db_path
        )
        for uid in affected
    }
    _refuse_stranding_the_last_admin(request, after, db_path=db_path)
    _revoke_before_saving(request, after, actor, db_path=db_path)
    for verb, uid in changes:
        if verb == "add":
            scim_store.add_group_member(group_id, uid, db_path=db_path)
        else:
            scim_store.remove_group_member(group_id, uid, db_path=db_path)
    _record_group(actor, "group.update", group_id, db_path=db_path)

    for uid in affected:
        _reconcile_member(request, uid, actor, db_path=db_path)
    updated = scim_store.get_group(group_id, db_path=db_path)
    assert updated is not None  # just fetched/patched
    return _scim_response(_group_resource(updated))


@router.put(
    "/Groups/{group_id}",
    responses=_answers(200, ScimGroupResource, 400, 404, 409, 413),
    openapi_extra=_takes(ScimGroupRequest),
)
@audited("group.update", logs=("provisioning",))
async def put_group(
    group_id: str, request: Request, actor: _Actor, db_path: DbPath
) -> JSONResponse:
    """RFC 7644 §3.5.1 full replace of a Group.

    ``displayName`` and ``members`` are replaced atomically (one transaction);
    role reconciliation then runs for every member added, removed, or kept —
    exactly as PATCH does: new members of a mapped group gain the role, removed
    members lose only SCIM-owned grants (ADR-0190), and a revoke that would
    remove the last admin surfaces as a SCIM 409 (ADR-0060). A blank new
    ``displayName`` is a 400, except when a member is removed: that is applied, and
    the group keeps its name.
    """
    payload = await _json_body(request)
    # Read after the body: while it arrives, another request can change the group.
    group = scim_store.get_group(group_id, db_path=db_path)
    if group is None:
        raise _ScimError(404, f"Group {group_id} not found", "invalidValue")
    fields = _parse_group_payload(payload)

    old_members = set(group.members)
    new_members = set(fields["member_ids"])
    if old_members - new_members and name_problem(fields["display_name"]):
        # The removal counts and the group keeps its name, as a user does who is deactivated.
        fields["display_name"] = group.display_name
    elif not fields["display_name"]:
        raise _ScimError(400, _NO_GROUP_NAME, "invalidValue")
    elif fields["display_name"] != group.display_name:
        _refuse_bad_name(fields["display_name"], "displayName")
    if len(new_members) > len(old_members):
        _hold_group_size(len(new_members))
    after = {
        uid: _names_after(
            uid, group_id, fields["display_name"] if uid in new_members else None,
            db_path=db_path,
        )
        for uid in sorted(old_members | new_members)
    }
    _refuse_stranding_the_last_admin(request, after, db_path=db_path)
    _revoke_before_saving(request, after, actor, db_path=db_path)
    updated = scim_store.replace_group(
        group_id,
        display_name=fields["display_name"],
        external_id=fields["external_id"],
        member_ids=fields["member_ids"],
        db_path=db_path,
    )
    if updated is None:  # pragma: no cover — row deleted between read and write
        raise _ScimError(404, f"Group {group_id} not found", "invalidValue")

    _record_group(actor, "group.update", group_id, db_path=db_path)

    # Reconcile the union: removed members lose SCIM-owned grants, added
    # members gain them, and kept members are remapped on a displayName rename.
    for uid in sorted(old_members | set(fields["member_ids"])):
        _reconcile_member(request, uid, actor, db_path=db_path)
    return _scim_response(_group_resource(updated))


@router.delete("/Groups/{group_id}", status_code=204, responses=_answers(204, None, 404, 409))
@audited("group.delete", logs=("provisioning",))
async def delete_group(group_id: str, request: Request, actor: _Actor, db_path: DbPath) -> Response:
    group = scim_store.get_group(group_id, db_path=db_path)
    if group is None:
        raise _ScimError(404, f"Group {group_id} not found", "invalidValue")
    members = list(group.members)
    after = {uid: _names_after(uid, group_id, None, db_path=db_path) for uid in members}
    _refuse_stranding_the_last_admin(request, after, db_path=db_path)
    _revoke_before_saving(request, after, actor, db_path=db_path)
    scim_store.delete_group(group_id, db_path=db_path)
    _record_group(actor, "group.delete", group_id, db_path=db_path)
    # After the group is gone, each member's role set is recomputed from the
    # groups that remain — dropping the role this group granted (if unique).
    for uid in members:
        _reconcile_member(request, uid, actor, db_path=db_path)
    return Response(status_code=204)
