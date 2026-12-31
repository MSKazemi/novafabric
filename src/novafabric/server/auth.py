"""OIDC token validation middleware for the NovaFabric REST API.

ADR-0018: OIDC Device Authorization Grant, JWKS cache with TTL.
ADR-0184 (experimental): secure-by-default local mode — when
``ServerConfig.oidc.issuer_url`` is empty, requests must present the
auto-generated local bearer token (subject ``local-admin``, role ``admin``).
Anonymous admin survives only behind the explicit ``insecure_no_auth`` opt-out.
"""

from __future__ import annotations

import logging
import math
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import httpx
import jwt
from fastapi import Request
from fastapi.responses import JSONResponse

from novafabric._token_env import UnusableTokenError
from novafabric.server.config import ServerConfig
from novafabric.server.local_token import LOCAL_ADMIN_SUBJECT, ensure_local_token

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# A registry that cannot be asked
# ---------------------------------------------------------------------------

#: ``Retry-After`` on the 503 a request gets while the registry cannot be read.
REGISTRY_RETRY_AFTER_SECONDS = 5
REGISTRY_UNAVAILABLE_MESSAGE = (
    "The server registry could not be read, so access could not be checked. "
    "Retry shortly."
)


class RegistryUnavailableError(Exception):
    """A store an access check has to ask could not answer (503).

    Not an ``_Unauthenticated``: nothing is known about the credential, and the
    ``insecure_no_auth`` fallbacks that swallow a refusal do not apply.
    """


@contextmanager
def registry_check(what: str) -> Iterator[None]:
    """Turn any failure of the store read inside into a refusal; log the detail."""
    try:
        yield
    except Exception as exc:
        logger.exception("%s failed; refusing the request", what)
        raise RegistryUnavailableError(what) from exc


async def registry_unavailable_handler(
    request: Request, exc: RegistryUnavailableError
) -> JSONResponse:
    from novafabric.server.errors import error_response

    response = error_response(503, "registry_unavailable", REGISTRY_UNAVAILABLE_MESSAGE)
    response.headers["Retry-After"] = str(REGISTRY_RETRY_AFTER_SECONDS)
    return response


# ---------------------------------------------------------------------------
# AuthContext
# ---------------------------------------------------------------------------


@dataclass
class AuthContext:
    """Resolved identity extracted from a validated JWT.

    subject:   token subject (email / sub claim)
    roles:     list of role strings from the token (e.g. ["reader", "writer"])
    workspace: optional ADR-0178 workspace binding carried by the credential
               (today: only ADR-0193 API keys set it). Additive (ADR-0208):
               consumed as usage-metering *attribution*; enforced at request
               time only when ``server.api_keys.enforce_workspace_binding``
               is on (ADR-0294 D2, experimental — ``server.key_binding``).
    inherits_subject_roles: whether ``require_role`` may add the subject's
               ``role_assignments`` and workspace/org memberships when the
               credential's own roles fall short (ADR-0178 §3). False for a
               credential that carries an explicit role set — an API key, an
               offline token minted with roles — so a least-privilege
               credential never acts with its owner's roles (review server-02).
    """

    subject: str
    roles: list[str] = field(default_factory=list)
    workspace: str | None = None
    # ADR-0246: when the credential carries a freshness signal (OIDC
    # ``auth_time``, else ``iat``; an offline token: its ``iat``), its POSIX
    # timestamp; None for credential classes without one (API keys, local
    # token, a role-less ``svc:`` service-account token) — the step-up gate
    # treats those as exempt.
    auth_time: float | None = None
    inherits_subject_roles: bool = True

    def has_role(self, role: str) -> bool:
        return role in self.roles


# Anonymous admin — ADR-0184: only reachable via the explicit
# ``insecure_no_auth`` opt-out (pre-0184 this was the no-OIDC default).
LOCAL_AUTH = AuthContext(subject="local", roles=["admin"])


def numeric_date(value: object) -> float | None:
    """*value* as a POSIX timestamp when it is a JWT NumericDate, else None.

    RFC 7519 §2 defines a NumericDate as a JSON number of seconds since the
    epoch. A bool, a string, NaN, an infinity, a negative number or an integer
    too large for a float is not one: each would otherwise either crash a
    ``float()`` call or make a freshness check meaningless (``inf`` is always
    fresh).
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        as_float = float(value)
    except OverflowError:
        return None
    if not math.isfinite(as_float) or as_float < 0:
        return None
    return as_float

# Asymmetric JWT algorithms accepted for JWKS/OIDC verification. Symmetric
# families (HS256/384/512) are deliberately excluded — accepting them here is
# the precondition for the RSA-public-key-as-HMAC-secret confusion attack.
_ALLOWED_JWT_ALGS = frozenset(
    {"RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "PS384", "PS512", "EdDSA"}
)

# ---------------------------------------------------------------------------
# JWKS cache
# ---------------------------------------------------------------------------


#: Floor between two JWKS fetch attempts, failed or not (review server-10).
JWKS_MIN_REFETCH_SECONDS = 30.0


class JwksCache:
    """Fetches and caches JWKS from an OIDC issuer.

    The cache is refreshed when the TTL expires or a ``kid`` is unknown (key
    rotation), but never more than once per ``min_refetch_seconds``, failed
    attempts included: an unauthenticated token with a random ``kid`` must not
    buy an IdP round-trip, and a down IdP must not be retried per request
    (review server-10). A lock makes concurrent misses share one attempt.
    :meth:`get_key` does blocking IO; async callers run it in a worker thread.
    """

    def __init__(
        self,
        issuer_url: str,
        ttl_seconds: int = 3600,
        *,
        min_refetch_seconds: float = JWKS_MIN_REFETCH_SECONDS,
    ) -> None:
        self._issuer_url = issuer_url.rstrip("/")
        self._ttl = ttl_seconds
        self._min_refetch = min_refetch_seconds
        self._keys: dict[str, Any] = {}  # kid → JWK dict
        self._fetched_at: float = float("-inf")  # never fetched → always stale
        self._attempted_at: float = float("-inf")
        self._jwks_uri: str | None = None  # from discovery, once found
        self._lock = threading.Lock()

    def _discover_jwks_uri(self) -> str:
        """The issuer's ``jwks_uri``, read from its OpenID discovery document.

        The JWKS location is the IdP's to publish, not a fixed path: Keycloak
        serves ``/protocol/openid-connect/certs`` and Okta ``/v1/keys``, neither
        of which answers ``/.well-known/jwks.json`` (review server-11). Without
        a usable discovery document, that conventional path is the fallback.
        The discovered location is kept; a failed discovery is retried with
        the next fetch.
        """
        if self._jwks_uri is not None:
            return self._jwks_uri
        discovery = f"{self._issuer_url}/.well-known/openid-configuration"
        try:
            resp = httpx.get(discovery, timeout=10)
            resp.raise_for_status()
            uri = resp.json().get("jwks_uri")
        except Exception as exc:  # noqa: BLE001
            logger.warning("OIDC discovery failed for %s: %s", discovery, exc)
            uri = None
        if isinstance(uri, str) and uri:
            self._jwks_uri = uri
            return uri
        return f"{self._issuer_url}/.well-known/jwks.json"

    def _fetch(self) -> None:
        """Fetch JWKS from the issuer and populate the in-memory key map."""
        jwks_uri = self._discover_jwks_uri()
        try:
            resp = httpx.get(jwks_uri, timeout=10)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("JWKS fetch failed for %s: %s", jwks_uri, exc)
            return
        keys: dict[str, Any] = {}
        for jwk in data.get("keys", []):
            kid = jwk.get("kid")
            if kid:
                keys[kid] = jwk
            else:
                # Keyless entry — store under empty string for fallback
                keys.setdefault("", jwk)
        self._keys = keys
        self._fetched_at = time.monotonic()
        logger.debug("JWKS cache refreshed: %d key(s)", len(self._keys))

    def _is_stale(self) -> bool:
        return (time.monotonic() - self._fetched_at) > self._ttl

    def _try_fetch(self) -> None:
        """Fetch unless an attempt was made within ``min_refetch_seconds``."""
        now = time.monotonic()
        if now - self._attempted_at < self._min_refetch:
            return
        self._attempted_at = now
        self._fetch()

    def get_key(self, kid: str | None) -> dict[str, Any] | None:
        """Return the JWK for *kid*, refreshing if stale or unknown."""
        lookup = kid or ""
        with self._lock:
            if self._is_stale():
                self._try_fetch()
            if lookup not in self._keys:
                # Unknown kid — could be key rotation; re-fetch, rate-limited.
                self._try_fetch()
            keys = self._keys
        return keys.get(lookup) or (keys.get("") if not kid else None)

    def flush(self) -> None:
        """Force a re-fetch on the next request (e.g. after ``flush-jwks``)."""
        with self._lock:
            self._fetched_at = float("-inf")
            self._attempted_at = float("-inf")
            self._keys = {}


# Module-level singleton; created lazily per-config.
_jwks_cache: JwksCache | None = None


def _get_jwks_cache(config: ServerConfig) -> JwksCache | None:
    global _jwks_cache  # noqa: PLW0603
    if not config.oidc.enabled:
        return None
    if _jwks_cache is None or _jwks_cache._issuer_url != config.oidc.issuer_url.rstrip("/"):
        _jwks_cache = JwksCache(
            config.oidc.issuer_url,
            ttl_seconds=getattr(config.oidc, "jwks_ttl_seconds", 3600),
        )
    return _jwks_cache


# ---------------------------------------------------------------------------
# Token verification
# ---------------------------------------------------------------------------

_AUTH_CONTEXT_KEY = "nova_auth_context"


def _verify_local_token(request: Request, config: ServerConfig) -> AuthContext:
    """Validate the local bearer token when OIDC is disabled (ADR-0184).

    The expected token is resolved once (env → token file → fresh, persisted
    mode 0600) and cached on the config. Comparison is constant-time.
    """
    expected = config.local_token
    if not expected:
        try:
            expected, _ = ensure_local_token()
        except UnusableTokenError as exc:
            logger.error("no request can be authenticated: %s", exc)
            raise _unauthenticated(
                "The server has no usable local token; its log says why."
            ) from None
        config.local_token = expected

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise _unauthenticated(
            "Local token required: OIDC is disabled, so requests must send "
            "'Authorization: Bearer <local-token>' (printed at startup; "
            "stored at $NOVAFABRIC_HOME/.server-token). See ADR-0184."
        )
    presented = auth_header.removeprefix("Bearer ").strip()
    if not secrets.compare_digest(presented.encode(), expected.encode()):
        # B6b: this is the fall-through for *every* credential class, so an
        # offline JWT that was never going to be accepted lands here and gets
        # told "Invalid local token" -- sending the operator to check
        # $NOVAFABRIC_HOME/.server-token for a credential they did not present.
        # The discriminator is the same one _try_offline_token uses.
        if presented.count(".") == 2:
            if config.offline_key_path:
                raise _unauthenticated(
                    "This is JWT-shaped, so it was tried as an offline token and "
                    "rejected: the signature did not verify against "
                    "NOVAFABRIC_OFFLINE_KEY_PATH, or the token is expired. It is "
                    "not the opaque local token either. See ADR-0018."
                )
            # B6a: the server ignores offline tokens entirely unless that env
            # var is set, and nothing else tells the operator that.
            raise _unauthenticated(
                "This is JWT-shaped, but offline-JWT authentication is DISABLED "
                "on this server: NOVAFABRIC_OFFLINE_KEY_PATH is not set, so "
                "tokens minted by `nova server issue-token` are never accepted. "
                "Start the server with NOVAFABRIC_OFFLINE_KEY_PATH=<public-key>, "
                "or send the opaque local token from "
                "$NOVAFABRIC_HOME/.server-token instead. See ADR-0018/ADR-0184."
            )
        raise _unauthenticated("Invalid local token")

    ctx = AuthContext(subject=LOCAL_ADMIN_SUBJECT, roles=["admin"])
    request.state.auth = ctx
    return ctx


# ADR-0193 (experimental): first-class API keys are prefix-dispatched before
# any JWT parsing — an ``nvfk_``-shaped bearer never falls through to the
# OIDC / offline-JWT / local-token paths.
API_KEY_PREFIX = "nvfk_"


def _try_api_key(request: Request) -> AuthContext | None:
    """Resolve an ``Authorization: Bearer nvfk_...`` credential (ADR-0193).

    Returns None when the bearer is not API-key-shaped (non-``nvfk_`` tokens
    follow the existing paths unchanged). Raises ``_Unauthenticated`` when an
    ``nvfk_``-shaped key is malformed, unknown, revoked, or expired, or when
    its owner was de-provisioned by SCIM (``active: false`` or deleted;
    ADR-0139) or is a disabled service account (spec I4). Raises
    ``RegistryUnavailableError`` when the registry cannot be read.
    """
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    raw_token = auth_header.removeprefix("Bearer ").strip()
    if not raw_token.startswith(API_KEY_PREFIX):
        return None

    from novafabric.server.api_keys import verify_key

    config = getattr(request.app.state, "config", None)
    configured = getattr(config, "db_path", None)
    db_path = Path(configured) if configured else None
    with registry_check("API-key lookup"):
        ctx = verify_key(raw_token, db_path=db_path)
    if ctx is None:
        raise _unauthenticated("Invalid, revoked, or expired API key")
    _refuse_if_deprovisioned(ctx.subject, credential="API key", db_path=db_path)
    if ctx.subject.startswith("svc:"):
        # Spec I4 for keys. A svc: owner with no account record stays valid:
        # `api-key create --owner` does not require one.
        from novafabric.server import workspace_store

        with registry_check("Service-account lookup"):
            account = workspace_store.get_service_account_by_name(
                ctx.subject.removeprefix("svc:"), db_path=db_path
            )
        if account is not None and account["disabled"]:
            raise _unauthenticated(
                f"API key refused: service account for subject {ctx.subject!r} is disabled"
            )
    # ADR-0294 D2 (experimental, opt-in): a bound key used outside its
    # workspace is refused with 403 before any route runs. No-op by default.
    from novafabric.server.key_binding import enforce_key_binding

    enforce_key_binding(request, ctx)
    request.state.auth = ctx
    return ctx


def _try_offline_token(request: Request, config: ServerConfig) -> AuthContext | None:
    """Accept an offline ed25519 JWT when ``offline_key_path`` is configured.

    ADR-0178 (experimental): service-account tokens are offline ed25519 JWTs
    (ADR-0018) with subject ``svc:<name>``. This path only activates when the
    operator configures ``NOVAFABRIC_OFFLINE_KEY_PATH`` AND the presented
    bearer credential is JWT-shaped (the opaque ADR-0184 local token never
    is), so pre-existing deployments are unaffected.

    Returns None when not applicable; raises ``_Unauthenticated`` when a
    JWT-shaped token fails verification, is revoked, belongs to a disabled
    or unknown service account (spec I4), or names a subject SCIM has
    de-provisioned (``active: false``; ADR-0139).
    """
    if not config.offline_key_path:
        return None
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    raw_token = auth_header.removeprefix("Bearer ").strip()
    if raw_token.count(".") != 2:
        return None  # not JWT-shaped — leave it to the local-token comparison

    from novafabric.server.offline_tokens import verify_offline_token

    try:
        ctx, token_id = verify_offline_token(
            raw_token, Path(config.offline_key_path), return_token_id=True
        )
    except sqlite3.Error as exc:  # the revocation list could not be read
        logger.exception("Offline-token audit lookup failed; refusing the request")
        raise RegistryUnavailableError("offline-token audit lookup") from exc
    except jwt.PyJWTError as exc:
        raise _unauthenticated(f"Invalid offline token: {exc}")
    except Exception as exc:  # noqa: BLE001 — any other failure is a clean 401
        if isinstance(exc, PermissionError) and exc.errno is None:  # revoked
            raise _unauthenticated(f"Invalid offline token: {exc}")
        # The key file, or the token list beside it: its path is not for a caller
        # who is not signed in.
        # The log names the key: an error about its content names no file.
        logger.error(
            "Offline token not checked with the key %s; refusing the request: %s: %s",
            config.offline_key_path, type(exc).__name__, exc,
        )
        raise _unauthenticated(
            "Invalid offline token: the server could not check it (see the server log)"
        ) from exc

    # A13: revocations recorded in the server registry (POST
    # /v0/admin/offline-tokens/{token_id}/revoke). The file beside the key, which
    # verify_offline_token already consulted, is absent on a server given only
    # the .pub. An unreadable registry fails closed (503).
    from novafabric.server import offline_revocations

    with registry_check("Offline-token revocation check"):
        revoked = offline_revocations.is_revoked(
            token_id, db_path=Path(config.db_path) if config.db_path else None
        )
    if revoked:
        raise _unauthenticated(f"Offline token '{token_id}' has been revoked")

    if ctx.subject.startswith("svc:"):
        # Spec I4: a disabled service account invalidates all its outstanding
        # tokens at verification time, independent of per-token revocation.
        from novafabric.server import workspace_store

        with registry_check("Service-account lookup"):
            account = workspace_store.get_service_account_by_name(
                ctx.subject.removeprefix("svc:"),
                db_path=Path(config.db_path) if config.db_path else None,
            )
        if account is None or account["disabled"]:
            raise _unauthenticated(
                f"Service account for subject {ctx.subject!r} is disabled or unknown"
            )

    _refuse_if_deprovisioned(
        ctx.subject,
        credential="Offline token",
        db_path=Path(config.db_path) if config.db_path else None,
    )

    request.state.auth = ctx
    return ctx


def _refuse_if_deprovisioned(
    subject: str, *, credential: str, db_path: Path | None, match_external_id: bool = False
) -> None:
    """Raise ``_Unauthenticated`` when SCIM de-provisioned *subject* (ADR-0139).

    SCIM spec ("Deactivation semantics"): a credential issued to a subject SCIM
    de-provisioned MUST fail validation. De-provisioning revokes the subject's
    role rows, but an OIDC token, an offline token minted with roles and an API
    key all carry their grant and never read those rows, so without this check
    they kept working. Covers ``active: false`` and a hard DELETE (tombstone). An
    unreadable identity store fails closed (503).
    """
    from novafabric.server import scim_store

    with registry_check(f"SCIM de-provisioning check of the {credential.lower()}"):
        deprovisioned = scim_store.is_deprovisioned(
            subject, db_path=db_path, match_external_id=match_external_id
        )
    if deprovisioned:
        raise _unauthenticated(
            f"{credential} refused: subject {subject!r} was de-provisioned by SCIM"
        )


def _unverified_issuer(raw_token: str) -> str | None:
    """The token's ``iss`` claim, read without verification (routing only)."""
    try:
        claims = jwt.decode(raw_token, options={"verify_signature": False})
    except jwt.exceptions.PyJWTError:
        return None
    issuer = claims.get("iss")
    return issuer if isinstance(issuer, str) else None


def _accepted_issuers(configured: str) -> list[str]:
    """The ``iss`` values a token may carry: the issuer exactly as configured.

    Matching only the slash-stripped form refused every token from an IdP
    whose ``iss`` ends in ``/`` (Auth0, review server-11); the stripped form is
    still accepted so a configured trailing slash keeps matching an ``iss``
    without one.
    """
    stripped = configured.rstrip("/")
    return [configured] if configured == stripped else [configured, stripped]


#: How far an OIDC ``auth_time`` may lie after the token's ``iat`` (clock
#: rounding). Authentication precedes issuance, so a later ``auth_time`` would
#: only make a token look fresh to the step-up gate for longer than it is.
AUTH_TIME_LEEWAY_SECONDS = 60.0


def _oidc_identity_claims(payload: dict[str, Any]) -> tuple[str, float]:
    """The subject and freshness time of a verified OIDC token (owner decision A15).

    ``sub`` must be a non-empty string: an empty subject must never
    authenticate. ``iat`` must be a NumericDate (PyJWT accepts any ``int()``-able
    value, a string included). ``auth_time``, when present, must be a
    NumericDate no later than ``iat`` (plus :data:`AUTH_TIME_LEEWAY_SECONDS`);
    it is the freshness time, else ``iat`` is. Any violation is a 401, never a
    500 from a bare ``float()``.
    """
    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise _unauthenticated("Invalid token: 'sub' claim must be a non-empty string")
    issued_at = numeric_date(payload.get("iat"))
    if issued_at is None:
        raise _unauthenticated("Invalid token: 'iat' claim must be a NumericDate")
    raw_auth_time = payload.get("auth_time")
    if raw_auth_time is None:
        return subject, issued_at
    auth_time = numeric_date(raw_auth_time)
    if auth_time is None:
        raise _unauthenticated("Invalid token: 'auth_time' claim must be a NumericDate")
    if auth_time > issued_at + AUTH_TIME_LEEWAY_SECONDS:
        raise _unauthenticated("Invalid token: 'auth_time' is later than 'iat'")
    return subject, auth_time


async def verify_token(request: Request) -> AuthContext:
    """FastAPI dependency that validates the Bearer JWT and returns AuthContext.

    Raises HTTP 401 (as JSONResponse) if the token is missing or invalid.
    OIDC disabled → requires the local bearer token (ADR-0184), unless the
    explicit ``insecure_no_auth`` opt-out restores anonymous LOCAL_AUTH.
    When ``offline_key_path`` is configured, offline ed25519 JWTs (service
    accounts, ADR-0178) are also accepted, in local and in OIDC mode.
    """
    config: ServerConfig = request.app.state.config

    # ADR-0193: API keys resolve first, in both OIDC and local modes. The
    # insecure_no_auth opt-out keeps its anonymous-admin behavior (matching
    # the offline-token path below).
    try:
        api_key_ctx = _try_api_key(request)
    except _Unauthenticated:
        if config.oidc.enabled or not config.insecure_no_auth:
            raise
        api_key_ctx = None
    if api_key_ctx is not None:
        return api_key_ctx

    if not config.oidc.enabled:
        try:
            offline_ctx = _try_offline_token(request, config)
        except _Unauthenticated:
            if not config.insecure_no_auth:
                raise
            # insecure opt-out keeps its pre-0178 anonymous-admin behavior
            offline_ctx = None
        if offline_ctx is not None:
            return offline_ctx
        if config.insecure_no_auth:
            request.state.auth = LOCAL_AUTH
            return LOCAL_AUTH
        return _verify_local_token(request, config)

    # Extract Bearer token
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise _unauthenticated("Missing or malformed Authorization header")

    raw_token = auth_header.removeprefix("Bearer ").strip()

    # Service-account tokens are minted whenever the offline key is configured,
    # OIDC or not, and carry a fixed issuer no IdP uses: verify them against the
    # offline key, never the IdP's key set (review server-15).
    from novafabric.server.offline_tokens import OFFLINE_TOKEN_ISSUER

    if config.offline_key_path and _unverified_issuer(raw_token) == OFFLINE_TOKEN_ISSUER:
        offline_ctx = _try_offline_token(request, config)
        if offline_ctx is not None:
            return offline_ctx

    # Peek at header to extract kid without full verification
    try:
        unverified_header = jwt.get_unverified_header(raw_token)
    except jwt.exceptions.DecodeError as exc:
        raise _unauthenticated(f"Malformed JWT: {exc}")

    kid: str | None = unverified_header.get("kid")
    alg: str = unverified_header.get("alg", "RS256")

    # Pin verification to asymmetric algorithms. The `alg` still comes from the
    # (untrusted) token header, but constraining it to the JWKS-appropriate set
    # forecloses the classic alg-confusion attack where an attacker submits an
    # HS256 token signed with the RSA public key as the HMAC secret.
    if alg not in _ALLOWED_JWT_ALGS:
        raise _unauthenticated(f"Unsupported JWT algorithm: {alg!r}")

    cache = _get_jwks_cache(config)
    if cache is None:
        # Shouldn't reach here; OIDC is supposed to be enabled
        request.state.auth = LOCAL_AUTH
        return LOCAL_AUTH

    # Blocking IdP IO: never on the event loop (review server-10).
    jwk = await anyio.to_thread.run_sync(cache.get_key, kid)
    if jwk is None:
        raise _unauthenticated("Unknown key ID — no matching JWKS key")

    # Validate signature + claims
    try:
        public_key = jwt.algorithms.get_default_algorithms()[alg].from_jwk(jwk)
        payload = jwt.decode(
            raw_token,
            key=public_key,
            algorithms=[alg],
            audience=config.oidc.audience,
            issuer=_accepted_issuers(config.oidc.issuer_url),
            options={"require": ["exp", "iss", "aud", "sub", "iat"]},
        )
    except jwt.ExpiredSignatureError:
        raise _unauthenticated("Token has expired")
    except jwt.InvalidAudienceError:
        raise _unauthenticated("Token audience mismatch")
    except jwt.InvalidIssuerError:
        raise _unauthenticated("Token issuer mismatch")
    except jwt.exceptions.PyJWTError as exc:
        raise _unauthenticated(f"Invalid token: {exc}")

    subject, auth_time = _oidc_identity_claims(payload)
    # Support both "roles" and "nova_roles" claim names
    # The IdP keeps a token it issued valid until ``exp``; SCIM de-provisioning
    # has to be enforced here (ADR-0139).
    _refuse_if_deprovisioned(
        subject,
        credential="OIDC token",
        db_path=Path(config.db_path) if config.db_path else None,
        match_external_id=True,
    )
    raw_roles: Any = payload.get("nova_roles") or payload.get("roles") or []
    roles: list[str] = list(raw_roles) if isinstance(raw_roles, list) else []

    ctx = AuthContext(subject=subject, roles=roles, auth_time=auth_time)
    request.state.auth = ctx
    return ctx


class _Unauthenticated(Exception):
    """Sentinel raised by verify_token to produce a 401 JSON response."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


def _unauthenticated(message: str) -> _Unauthenticated:
    return _Unauthenticated(message)


async def unauthenticated_handler(request: Request, exc: _Unauthenticated) -> JSONResponse:
    from novafabric.server.challenge import bearer_challenge
    from novafabric.server.errors import error_response

    answer = error_response(401, "unauthenticated", str(exc))
    answer.headers.update(bearer_challenge(request))
    return answer


# ---------------------------------------------------------------------------
# JWKS flush helper (called by admin endpoint)
# ---------------------------------------------------------------------------


def flush_jwks_cache() -> None:
    """Invalidate the in-memory JWKS cache so the next request re-fetches."""
    if _jwks_cache is not None:
        _jwks_cache.flush()
