# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Import an identity provider's delegation token as delegation evidence (experimental).

The input is a signed JWT in compact form that carries an RFC 8693 ``act`` claim:
the issuer states that ``act.sub`` (the current actor) acts for ``sub``. The token
is verified offline against keys the operator pinned, and the result can head a
:class:`~novafabric.trust.delegation.DelegationChain` signed by that actor.

Everything fails closed: an unknown issuer, key or algorithm, a missing ``act``,
``scope`` or ``exp`` claim, an expired token, or a chain that asks for more than
the token granted raises :class:`DelegationTokenError` or
:class:`~novafabric.trust.delegation.DelegationError`.

What a pass does **not** show: that the token was used for a particular run, or
that it had not been revoked (no revocation source is consulted). The token is
never stored; the result keeps its SHA-256 digest and selected claims. Those
claims include identifiers such as ``sub``, which may be personal data.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, utils
from pydantic import BaseModel, Field

from novafabric._decode_error import without_document
from novafabric.trust.delegation import (
    DelegationChain,
    DelegationError,
    Principal,
    verify_delegation_chain,
)

#: Upper bound on the compact token, checked before anything is decoded.
MAX_TOKEN_BYTES = 16 * 1024
#: Upper bound on nested ``act`` claims.
MAX_ACT_DEPTH = 8

_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")


class DelegationTokenError(DelegationError):
    """A delegation token was refused. Messages never include token content."""


class TrustedIssuer(BaseModel):
    """One pinned trust anchor: an issuer, the expected audience, and its public keys."""

    model_config = {"frozen": True, "extra": "forbid"}

    issuer: str = Field(..., min_length=1, description="Exact expected 'iss' claim")
    audience: str = Field(..., min_length=1, description="Value 'aud' must contain")
    keys: dict[str, str] = Field(..., description="Key id ('kid') to PEM public key")


class ImportedDelegation(BaseModel):
    """What a verified token said. Holds a digest of the token, never the token."""

    model_config = {"frozen": True}

    issuer: str
    key_id: str
    algorithm: Literal["EdDSA", "ES256", "RS256"]
    audience: str
    subject: str = Field(..., description="Who the issuer says is being acted for")
    actor: str = Field(..., description="Current actor (outermost 'act.sub')")
    prior_actors: tuple[str, ...] = Field(
        default=(),
        description="Nested 'act' subjects, newest first. Issuer-asserted history; "
        "RFC 8693 does not let them count for access decisions.",
    )
    scope: tuple[str, ...]
    issued_at: str | None
    not_before: str | None
    expires_at: str
    token_id: str | None
    token_sha256: str
    verified_at: str
    revocation: Literal["not_checked"] = "not_checked"
    run_binding: Literal["not_proven"] = "not_proven"


class TokenDelegationResult(BaseModel):
    """A verified token, plus the chain it heads when one was supplied."""

    model_config = {"frozen": True}

    imported: ImportedDelegation
    effective_principal_id: str
    effective_scope: frozenset[str]
    chain_verified: bool


def _decode_segment(segment: str) -> bytes:
    if not _SEGMENT.fullmatch(segment):
        raise DelegationTokenError("token segment is not unpadded base64url")
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (binascii.Error, ValueError) as exc:
        raise DelegationTokenError("token segment is not unpadded base64url") from exc


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise DelegationTokenError("token JSON repeats a member name")
    return out


def _json_object(segment: str, what: str) -> dict[str, Any]:
    raw = _decode_segment(segment)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        # A lone surrogate escape parses but cannot be written out again.
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise DelegationTokenError(f"token {what} is not valid JSON") from without_document(exc)
    if not isinstance(value, dict):
        raise DelegationTokenError(f"token {what} is not a JSON object")
    return value


def _verify_signature(
    pem: str, algorithm: object, signature: bytes, signed: bytes
) -> Literal["EdDSA", "ES256", "RS256"]:
    """Verify with a pinned key whose type matches ``alg``; return the algorithm used."""
    try:
        key = serialization.load_pem_public_key(pem.encode("utf-8"))
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise DelegationTokenError("the pinned key is not a usable PEM public key") from exc
    try:
        if algorithm == "EdDSA" and isinstance(key, ed25519.Ed25519PublicKey):
            key.verify(signature, signed)
            return "EdDSA"
        if (
            algorithm == "ES256"
            and isinstance(key, ec.EllipticCurvePublicKey)
            and isinstance(key.curve, ec.SECP256R1)
            and len(signature) == 64
        ):
            r = int.from_bytes(signature[:32], "big")
            s = int.from_bytes(signature[32:], "big")
            key.verify(utils.encode_dss_signature(r, s), signed, ec.ECDSA(hashes.SHA256()))
            return "ES256"
        if algorithm == "RS256" and isinstance(key, rsa.RSAPublicKey) and key.key_size >= 2048:
            key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
            return "RS256"
    except (InvalidSignature, ValueError) as exc:
        raise DelegationTokenError("token signature is invalid") from exc
    raise DelegationTokenError("token algorithm is unsupported or does not match the pinned key")


def _text(claims: dict[str, Any], name: str) -> str:
    value = claims.get(name)
    if not isinstance(value, str) or not value:
        raise DelegationTokenError(f"token claim '{name}' is missing or not a string")
    return value


def _time(claims: dict[str, Any], name: str) -> datetime | None:
    if name not in claims:
        return None
    value = claims[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DelegationTokenError(f"token claim '{name}' is not a number")
    try:
        if not math.isfinite(value):
            raise DelegationTokenError(f"token claim '{name}' is not finite")
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise DelegationTokenError(f"token claim '{name}' is out of range") from exc


def _scope(claims: dict[str, Any]) -> frozenset[str]:
    """``scope`` (RFC 8693 string) or ``scp`` (string or list); they must agree."""
    found: list[frozenset[str]] = []
    for name in ("scope", "scp"):
        if name not in claims:
            continue
        value = claims[name]
        if isinstance(value, str):
            found.append(frozenset(value.split()))
        elif (
            name == "scp"
            and isinstance(value, list)
            and all(isinstance(v, str) and v for v in value)
        ):
            found.append(frozenset(value))
        else:
            raise DelegationTokenError(f"token claim '{name}' has the wrong type")
    if not found or not found[0]:
        raise DelegationTokenError("token grants no scope ('scope' or 'scp')")
    if len(set(found)) > 1:
        raise DelegationTokenError("token claims 'scope' and 'scp' disagree")
    return found[0]


def _actors(claims: dict[str, Any], issuer: str) -> tuple[str, tuple[str, ...]]:
    """The current actor and the prior ones from the nested ``act`` claims."""
    subjects: list[str] = []
    node: dict[str, Any] = claims
    while "act" in node:
        act = node["act"]
        if not isinstance(act, dict):
            raise DelegationTokenError("token claim 'act' is not an object")
        if len(subjects) >= MAX_ACT_DEPTH:
            raise DelegationTokenError("token 'act' claims are nested too deeply")
        # An actor named by another issuer would need its own anchor: refuse it.
        if not subjects and act.get("iss", issuer) != issuer:
            raise DelegationTokenError("the current actor is named by a different issuer")
        subjects.append(_text(act, "sub"))
        node = act
    if not subjects:
        raise DelegationTokenError("token has no 'act' claim: it records no delegation")
    return subjects[0], tuple(subjects[1:])


def _aware(at: datetime | None) -> datetime:
    if at is None:
        return datetime.now(timezone.utc)
    if at.tzinfo is None:
        raise DelegationTokenError("'at' must carry a timezone")
    return at


def import_delegation_token(
    token: str,
    *,
    trusted_issuers: Sequence[TrustedIssuer],
    at: datetime | None = None,
) -> ImportedDelegation:
    """Verify a delegation JWT against pinned anchors and return what it said.

    Args:
        token: compact JWS (``header.payload.signature``).
        trusted_issuers: the only keys that are used; key URLs or keys carried in
            the token header are ignored.
        at: the instant the token must have been valid, default now. Pass a run's
            start time to ask whether it was valid then.

    Raises:
        DelegationTokenError: the token is malformed, untrusted, badly signed,
            outside its validity window, or does not describe a delegation.
    """
    at = _aware(at)
    if not token.isascii() or len(token) > MAX_TOKEN_BYTES:
        raise DelegationTokenError("token is too large or not ASCII")
    parts = token.split(".")
    if len(parts) != 3:
        raise DelegationTokenError("token is not a signed compact JWT")
    header = _json_object(parts[0], "header")
    claims = _json_object(parts[1], "payload")
    signature = _decode_segment(parts[2])

    if "crit" in header or "b64" in header:
        raise DelegationTokenError("token header uses an unsupported extension")
    key_id = _text(header, "kid")
    issuer = _text(claims, "iss")
    audiences = claims.get("aud")
    if isinstance(audiences, str):
        audiences = [audiences]
    if not isinstance(audiences, list):
        raise DelegationTokenError("token claim 'aud' is missing or malformed")
    anchors = [a for a in trusted_issuers if a.issuer == issuer and a.audience in audiences]
    if not anchors:
        raise DelegationTokenError("token issuer and audience match no trust anchor")
    anchor = next((a for a in anchors if key_id in a.keys), None)
    if anchor is None:
        raise DelegationTokenError("token key id is not pinned for this issuer")
    algorithm = _verify_signature(
        anchor.keys[key_id],
        header.get("alg"),
        signature,
        f"{parts[0]}.{parts[1]}".encode("ascii"),
    )

    expires = _time(claims, "exp")
    if expires is None:
        raise DelegationTokenError("token has no expiry")
    not_before = _time(claims, "nbf")
    issued = _time(claims, "iat")
    if expires <= at:
        raise DelegationTokenError("token had expired at the checked time")
    if not_before is not None and not_before > at:
        raise DelegationTokenError("token was not yet valid at the checked time")
    if issued is not None and issued > at:
        raise DelegationTokenError("token was issued after the checked time")

    actor, prior = _actors(claims, issuer)
    return ImportedDelegation(
        issuer=issuer,
        key_id=key_id,
        algorithm=algorithm,
        audience=anchor.audience,
        subject=_text(claims, "sub"),
        actor=actor,
        prior_actors=prior,
        scope=tuple(sorted(_scope(claims))),
        issued_at=issued.isoformat() if issued else None,
        not_before=not_before.isoformat() if not_before else None,
        expires_at=expires.isoformat(),
        token_id=_text(claims, "jti") if "jti" in claims else None,
        token_sha256=hashlib.sha256(token.encode("ascii")).hexdigest(),
        verified_at=at.isoformat(),
    )


def verify_token_delegation(
    token: str,
    *,
    trusted_issuers: Sequence[TrustedIssuer],
    chain: DelegationChain | None = None,
    actor_keys: Sequence[Principal] = (),
    at: datetime | None = None,
) -> TokenDelegationResult:
    """Verify a token and, when given, the delegation chain its actor signed onward.

    The chain's first granter must be the token's actor, under a key the caller
    lists in *actor_keys* (the token itself binds no Ed25519 key to the actor).
    No hop may hold a scope the token did not grant, or outlive the token.

    Raises:
        DelegationTokenError: the token is refused, or the chain exceeds it.
        DelegationError: the chain itself does not verify.
    """
    at = _aware(at)
    imported = import_delegation_token(token, trusted_issuers=trusted_issuers, at=at)
    if chain is None:
        return TokenDelegationResult(
            imported=imported,
            effective_principal_id=imported.actor,
            effective_scope=frozenset(imported.scope),
            chain_verified=False,
        )
    roots = [p for p in actor_keys if p.id == imported.actor]
    if not roots:
        raise DelegationTokenError("no key is pinned for the token's actor")
    try:
        result = verify_delegation_chain(chain, trusted_roots=roots, now=at)
        first = chain.grants[0]
        first_expiry = datetime.fromisoformat(first.not_after.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DelegationTokenError("delegation chain has an unreadable expiry") from exc
    if first_expiry.tzinfo is None:
        first_expiry = first_expiry.replace(tzinfo=timezone.utc)
    # The chain verifier already holds every later hop inside the first one.
    if not frozenset(first.scope) <= frozenset(imported.scope):
        raise DelegationTokenError("delegation chain grants more than the token did")
    if first_expiry > datetime.fromisoformat(imported.expires_at):
        raise DelegationTokenError("delegation chain outlives the token")
    return TokenDelegationResult(
        imported=imported,
        effective_principal_id=result.effective_principal.id,
        effective_scope=result.effective_scope,
        chain_verified=True,
    )


__all__ = [
    "MAX_ACT_DEPTH",
    "MAX_TOKEN_BYTES",
    "DelegationTokenError",
    "ImportedDelegation",
    "TokenDelegationResult",
    "TrustedIssuer",
    "import_delegation_token",
    "verify_token_delegation",
]
