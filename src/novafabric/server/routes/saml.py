"""SAML SP browser endpoints — /v0/auth/saml (ADR-0138, experimental partial).

Endpoints:
  GET  /v0/auth/saml/metadata   SP metadata XML for IdP registration (works today)
  GET  /v0/auth/saml/login      SP-initiated SSO entry (302 when opted in, else 501)
  POST /v0/auth/saml/acs        Assertion Consumer Service (verifies when opted in, else 501)

All endpoints return 404 unless the ``server.saml`` config block is present with
``enabled: true`` — absent block ⇒ behavior identical to a build without SAML.

The signxml-backed signature verifier (``server.saml_verify``) cleared the
ADR-0024 license gate the §D5 note described, so login/ACS can now consume
assertions — but **only** when the operator explicitly sets
``server.saml.experimental_acs_enabled: true``. Without that opt-in the endpoints
still refuse with 501 and the ACS never parses the posted XML (the safe default).
Even opted in, a Security-Architect review remains a pre-production blocking
condition (a standing project rule). NovaFabric never consumes an assertion without a verified
signature under an XXE-hardened parser.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from novafabric._bounded_read import read_regular_text
from novafabric.serve.mutation_audit import unrecorded
from novafabric.server import route_audit
from novafabric.server.challenge import bearer_challenge
from novafabric.server.config import ServerConfig
from novafabric.server.errors import NotFoundError, error_response
from novafabric.server.saml import (
    SamlConfig,
    SamlVerifierUnavailableError,
    render_sp_metadata,
    require_signature_verifier,
)
from novafabric.server.schemas import CHALLENGE_HEADERS, ErrorEnvelope, error_responses

if TYPE_CHECKING:
    from novafabric.server.saml import (
        AssertionReplayStore,
        ParsedAssertion,
        PendingAuthnRequests,
    )

router = APIRouter(prefix="/auth/saml", tags=["auth"])


def _enabled_saml_config(request: Request) -> SamlConfig:
    """Return the enabled SAML config or raise 404 (backend disabled)."""
    config: ServerConfig = request.app.state.config
    saml = config.saml
    if saml is None or not saml.enabled:
        raise NotFoundError("SAML backend is not configured on this server")
    return saml


def _d5_refusal(exc: SamlVerifierUnavailableError) -> JSONResponse:
    return error_response(501, "saml_not_available", str(exc))


@router.get(
    "/metadata",
    response_model=None,
    response_class=Response,
    responses={
        200: {
            "description": "The service-provider metadata.",
            "content": {"application/samlmetadata+xml": {"schema": {"type": "string"}}},
        },
        **error_responses(404),
    },
)
async def sp_metadata(request: Request) -> Response:
    """Emit this SP's SAML metadata XML (entity ID, ACS URL, SP cert).

    Read-only, unauthenticated (metadata is public by design), no side effects.
    """
    saml = _enabled_saml_config(request)
    xml = render_sp_metadata(saml)
    return Response(content=xml, media_type="application/samlmetadata+xml")


def _acs_replay_store(request: Request) -> "AssertionReplayStore":
    """Return the app-scoped assertion replay store (created once, ADR-0138 V8)."""
    from novafabric.server.saml import AssertionReplayStore

    store = getattr(request.app.state, "saml_replay_store", None)
    if store is None:
        store = AssertionReplayStore()
        request.app.state.saml_replay_store = store
    return store


def _pending_requests(request: Request) -> "PendingAuthnRequests":
    """Return the app-scoped, bounded set of outstanding AuthnRequest IDs (V9)."""
    from novafabric.server.saml import PendingAuthnRequests

    pending = getattr(request.app.state, "saml_pending_requests", None)
    if pending is None:
        pending = PendingAuthnRequests()
        request.app.state.saml_pending_requests = pending
    return pending


def _record_rejection(
    request: Request,
    saml: SamlConfig,
    reason: str,
    parsed: "ParsedAssertion | None",
    *,
    signature_verified: bool = False,
) -> bool:
    """Record a reject decision, within the budget. False when a due record was lost."""
    from novafabric.server.saml import RejectionRecordBudget, rejected_audit_fields

    budget = getattr(request.app.state, "saml_rejection_budget", None)
    if budget is None:
        budget = RejectionRecordBudget()
        request.app.state.saml_rejection_budget = budget
    # The record names nothing of an assertion that was not parsed, but one whose
    # signature held is counted with the verified ones: unsigned posts cannot crowd it out.
    verified = signature_verified or parsed is not None
    omitted = budget.take(verified=verified)
    if omitted is None:
        return True
    fields = rejected_audit_fields(saml, reason, parsed)
    if omitted:
        fields["rejections_not_recorded"] = omitted
    written = route_audit.write(
        "saml_sign_in",
        operation="POST /v0/auth/saml/acs",
        actor=str(fields.get("sub_hash", "anonymous")),
        args=fields,
        error="saml_assertion_rejected",
    )
    if not written:
        budget.not_written(verified=verified, omitted=omitted)
    return written


@router.get(
    "/login",
    response_model=None,
    responses={
        200: {"description": "Never answered: a sign-in that starts is the 302."},
        302: {
            "description": "To the identity provider's sign-in page.",
            "headers": {"Location": {"schema": {"type": "string"}}},
        },
        **error_responses(404, 501),
    },
)
async def sp_initiated_login(request: Request) -> Response:
    """SP-initiated SSO entry point.

    Refuses (501) unless the experimental ACS is opted in (a flow whose assertion
    could never be verified would strand the user at the IdP). When enabled,
    redirects (302) to the IdP SSO URL with a deflated, base64-encoded
    ``SAMLRequest`` (HTTP-Redirect binding).
    """
    saml = _enabled_saml_config(request)
    try:
        require_signature_verifier(saml)
    except SamlVerifierUnavailableError as exc:
        return _d5_refusal(exc)

    import base64
    import urllib.parse
    import zlib
    from datetime import datetime, timezone

    from fastapi.responses import RedirectResponse

    now = datetime.now(timezone.utc)
    request_id = "_" + now.strftime("%Y%m%d%H%M%S%f") + base64.b32encode(
        zlib.crc32(saml.acs_url.encode()).to_bytes(4, "big")
    ).decode().rstrip("=").lower()
    issue_instant = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    # Configured URLs often carry `&`, which XML takes only as `&amp;`.
    quoted = {'"': "&quot;"}
    acs_url = escape(saml.acs_url, quoted)
    destination = escape(saml.idp.sso_url, quoted)
    authn_request = (
        '<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" '
        'xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" '
        f'ID="{request_id}" Version="2.0" IssueInstant="{issue_instant}" '
        'ProtocolBinding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST" '
        f'AssertionConsumerServiceURL="{acs_url}" Destination="{destination}">'
        f"<saml:Issuer>{escape(saml.sp_entity_id)}</saml:Issuer>"
        "</samlp:AuthnRequest>"
    )
    # HTTP-Redirect binding: raw DEFLATE (no zlib header) + base64 + urlencode.
    deflated = zlib.compress(authn_request.encode())[2:-4]
    saml_request = base64.b64encode(deflated).decode()
    sep = "&" if "?" in saml.idp.sso_url else "?"
    redirect_url = f"{saml.idp.sso_url}{sep}SAMLRequest={urllib.parse.quote(saml_request)}"
    # Remember the request id so the ACS can enforce InResponseTo (V7).
    _pending_requests(request).add(request_id)
    return RedirectResponse(redirect_url, status_code=302)


@router.post(
    "/acs",
    response_model=None,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/x-www-form-urlencoded": {
                    "schema": {
                        "type": "object",
                        "required": ["SAMLResponse"],
                        "properties": {
                            "SAMLResponse": {
                                "type": "string",
                                "description": "The base64-encoded response. Other fields, "
                                "`RelayState` among them, are ignored.",
                            }
                        },
                    }
                }
            },
        }
    },
    responses={
        200: {
            "description": "Not answered yet: this server cannot issue a session for a "
            "SAML sign-in, so a verified assertion is answered with 501."
        },
        **error_responses(400, 404, 500),
        401: {
            "model": ErrorEnvelope,
            "description": "The assertion was rejected.",
            "headers": CHALLENGE_HEADERS,
        },
        501: {
            "model": ErrorEnvelope,
            "description": "SAML sign-in is not enabled (`saml_not_available`), or the "
            "assertion verified but this server cannot issue a session for it yet "
            "(`saml_session_unavailable`).",
        },
    },
)
async def assertion_consumer_service(request: Request) -> Response:
    """Assertion Consumer Service (HTTP-POST binding).

    Refuses (501) unless the experimental ACS is opted in. When enabled: verify
    the XML-DSIG signature and parse under an XXE-hardened parser (V1/V2/V10),
    apply the policy rules (V3–V9, V11), map attributes to roles and resolve the
    subject. Any failure rejects with 401. A verified assertion is answered 501
    ``saml_session_unavailable``: the server has no session credential for a SAML
    login yet (review server-12). Error messages never carry assertion contents
    (the closed audit rule).
    """
    saml = _enabled_saml_config(request)
    try:
        require_signature_verifier(saml)
    except SamlVerifierUnavailableError as exc:
        return _d5_refusal(exc)

    import base64
    import binascii

    from novafabric.server.saml import (
        SamlValidationError,
        build_audit_record,
        map_attributes_to_roles,
        resolve_subject,
        validate_assertion_policy,
    )
    from novafabric.server.saml_verify import parse_and_verify_response

    form = await request.form()
    saml_response_b64 = form.get("SAMLResponse")
    if not saml_response_b64 or not isinstance(saml_response_b64, str):
        return error_response(400, "saml_missing_response", "SAMLResponse form field is required")
    try:
        response_xml = base64.b64decode(saml_response_b64, validate=True)
    except (binascii.Error, ValueError):
        return error_response(400, "saml_bad_encoding", "SAMLResponse is not valid base64")

    try:
        idp_cert_pem = read_regular_text(saml.idp.x509_cert_path)
    except OSError:
        return error_response(500, "saml_idp_cert_unreadable", "IdP certificate could not be read")

    pending = _pending_requests(request)
    parsed = None
    try:
        parsed = parse_and_verify_response(response_xml, idp_cert_pem=idp_cert_pem)
        validate_assertion_policy(
            parsed,
            saml,
            replay_store=_acs_replay_store(request),
            pending_request_ids=pending,
        )
        subject = resolve_subject(parsed, saml)
        roles: list[str] = []
        if saml.attribute_role_map is not None:
            roles = map_attributes_to_roles(saml.attribute_role_map, parsed.attributes)
    except SamlValidationError as exc:
        # exc.reason is the redaction-safe machine code (never assertion contents).
        answer = error_response(
            401, "saml_assertion_rejected", f"SAML assertion rejected: {exc.reason}"
        )
        # No scheme is registered for an assertion: this names what the API itself takes.
        answer.headers.update(bearer_challenge(request))
        kept = _record_rejection(
            request, saml, exc.reason, parsed, signature_verified=exc.signature_verified
        )
        return answer if kept else unrecorded(answer)

    if parsed.in_response_to:
        pending.discard(parsed.in_response_to)
    # The subject is often an email address and the log is append-only: hash only.
    record = build_audit_record(
        accepted=True,
        assertion_id=parsed.assertion_id,
        idp_entity_id=saml.idp.entity_id,
        subject=subject,
        mapped_roles=roles,
        idp_initiated=parsed.in_response_to is None,
    )
    recorded = route_audit.write(
        "saml_sign_in",
        operation="POST /v0/auth/saml/acs",
        actor=record.sub_hash,
        args=record.model_dump(mode="json", exclude_none=True),
        error="saml_session_unavailable",
    )

    # The assertion verified, but no credential this server issues for it is
    # accepted by any auth path: the HS256 demo token it once returned was
    # refused in every mode, so "200 + access_token" was a login that could not
    # authenticate a request (review server-12). Say so until a session
    # credential exists (ADR-0138).
    answer = error_response(
        501,
        "saml_session_unavailable",
        "The SAML assertion verified, but this server cannot yet issue a session "
        "for a SAML login. Authenticate with OIDC, an API key or an offline token.",
        {"assertion_verified": True},
    )
    return answer if recorded else unrecorded(answer)
