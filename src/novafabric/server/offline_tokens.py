"""Offline token subsystem for airgapped / SLURM deployments.

ADR-0018: ed25519 keypair; JWT signing without an OIDC provider.

Schema
------
token_audit table (SQLite) — created in the same DB as the asset registry:

    CREATE TABLE IF NOT EXISTS token_audit (
        token_id   TEXT PRIMARY KEY,
        subject    TEXT NOT NULL,
        roles      TEXT NOT NULL,   -- JSON array
        issued_at  TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked    INTEGER NOT NULL DEFAULT 0
    )
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, overload

try:
    import jwt
except ImportError as _exc:  # pragma: no cover - exercised via the degradation test
    # ADR-0222 OQ-2 moved PyJWT out of the core install and into `server`, the
    # only tier that uses it. This module is reachable from the CLI
    # (`nova server issue-token` / `revoke-token`), so the failure has to name
    # the exact extra that fixes it rather than surfacing a bare
    # "No module named 'jwt'".
    raise ImportError(
        "PyJWT is not installed — offline tokens require it. "
        "Install it with: pip install 'novafabric[server]'"
    ) from _exc

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)

from novafabric._bounded_read import read_regular_bytes
from novafabric._safe_path import atomic_write_bytes, write_private_file
from novafabric._sqlite_util import (
    database_is_absent,
    naming_database,
    refuse_database_in_sealed_capsule,
)
from novafabric.server.auth import AuthContext, numeric_date

logger = logging.getLogger(__name__)

_ALGORITHM = "EdDSA"

#: Suffix ``generate_keypair`` gives the public half of a keypair.
PUBLIC_KEY_SUFFIX = ".pub"

#: Private-key file names tried, in order, for a ``<stem>.pub`` path (L22).
_PRIVATE_KEY_SUFFIXES = (".pem", ".key", "")


class OfflineKeyError(ValueError):
    """The offline key path cannot be used for the requested operation.

    Raised when signing is asked of a public key: a ``.pub`` path with no private
    sibling, or a file that holds a public key under another name.
    """


def signing_key_path(key_path: Path) -> Path:
    """The private signing key for a ``NOVAFABRIC_OFFLINE_KEY_PATH`` value (L22).

    The variable names ONE keypair by either of its files: the private key (what
    ``nova server issue-token`` signs with) or its ``.pub`` sibling (all a server
    needs to verify). A ``<stem>.pub`` path maps to the first existing
    ``<stem>.pem`` / ``<stem>.key`` / ``<stem>``, else to ``<stem>.pem`` (which
    the caller finds missing). Any other path is the private key itself.
    """
    if key_path.suffix != PUBLIC_KEY_SUFFIX:
        return key_path
    candidates = [key_path.with_suffix(suffix) for suffix in _PRIVATE_KEY_SUFFIXES]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def names_public_key_only(key_path: Path) -> bool:
    """True when *key_path* is an existing ``.pub`` file whose private sibling is missing.

    That is a verify-only key: signing must refuse, and generating a fresh keypair
    there would replace a public key servers already trust. A ``.pub`` path where
    neither file exists yet is not this case — a keypair may be generated at
    :func:`signing_key_path` and will write exactly that ``.pub``.
    """
    return (
        key_path.suffix == PUBLIC_KEY_SUFFIX
        and key_path.exists()
        and not signing_key_path(key_path).exists()
    )

# ---------------------------------------------------------------------------
# Keypair generation
# ---------------------------------------------------------------------------


def generate_keypair(path: Path) -> tuple[Path, Path]:
    """Generate an ed25519 keypair.

    Writes:
    - private key PEM to *path* (mode 0o600)
    - public  key PEM to *path*.with_suffix('.pub')

    Returns (private_path, public_path).
    """
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(path)
    check_export_target(path.with_suffix(".pub"))
    path.parent.mkdir(parents=True, exist_ok=True)
    private_key = Ed25519PrivateKey.generate()
    priv_pem = private_key.private_bytes(
        encoding=Encoding.PEM,
        format=PrivateFormat.PKCS8,
        encryption_algorithm=NoEncryption(),
    )
    pub_pem = private_key.public_key().public_bytes(
        encoding=Encoding.PEM,
        format=PublicFormat.SubjectPublicKeyInfo,
    )
    # 0600 from the first byte, durable, never written through a link planted at
    # *path* (the old O_TRUNC open followed one); replaces a pre-existing file.
    write_private_file(path, priv_pem)
    pub_path = path.with_suffix(".pub")
    atomic_write_bytes(pub_path, pub_pem)
    logger.info("Generated ed25519 keypair at %s", path)
    return path, pub_path


# ---------------------------------------------------------------------------
# Token audit database helpers
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE IF NOT EXISTS token_audit (
    token_id   TEXT PRIMARY KEY,
    subject    TEXT NOT NULL,
    roles      TEXT NOT NULL,
    issued_at  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked    INTEGER NOT NULL DEFAULT 0
)
"""


def _get_conn(db_path: Path) -> sqlite3.Connection:
    refuse_database_in_sealed_capsule(db_path)
    with naming_database(db_path):
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA secure_delete=ON")  # zero what is deleted
        conn.execute(_DDL)
        conn.commit()
    return conn


def _token_db_path(key_path: Path) -> Path:
    """Derive the SQLite path for offline token audit records.

    Stored alongside the private key as ``<key_name>-tokens.db``.
    """
    stem = key_path.stem
    return key_path.parent / f"{stem}-tokens.db"


# ---------------------------------------------------------------------------
# Issue / revoke / verify
# ---------------------------------------------------------------------------


#: The ``iss`` of every offline token; how ``verify_token`` routes one in OIDC mode.
OFFLINE_TOKEN_ISSUER = "nova-offline"


def issue_token(
    subject: str,
    roles: list[str],
    expires_in_days: int,
    key_path: Path,
    *,
    db_path: Path | None = None,
) -> str:
    """Sign a JWT with the ed25519 private key at *key_path*.

    The token record is persisted in the audit DB adjacent to the key.
    Returns the encoded JWT string. *key_path* may name the keypair's ``.pub``
    file; the private sibling is used (:func:`signing_key_path`).

    Raises:
        OfflineKeyError: *key_path* names a public key with no private sibling, or
            the file holds a public key.
    """
    if names_public_key_only(key_path):
        raise OfflineKeyError(
            f"{key_path} is a public key and no private key sits next to it "
            f"({signing_key_path(key_path)}); issuing a token needs the private key"
        )
    key_path = signing_key_path(key_path)
    priv_key = _load_private_key(key_path)

    token_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=expires_in_days)

    payload = {
        "jti": token_id,
        "sub": subject,
        "nova_roles": roles,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
        "iss": OFFLINE_TOKEN_ISSUER,
    }
    token = jwt.encode(payload, priv_key, algorithm=_ALGORITHM)

    # Persist audit record
    _db = db_path or _token_db_path(key_path)
    conn = _get_conn(_db)
    try:
        conn.execute(
            """
            INSERT INTO token_audit
                (token_id, subject, roles, issued_at, expires_at, revoked)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (
                token_id,
                subject,
                json.dumps(roles),
                now.isoformat(),
                expires_at.isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    logger.info("Issued offline token %s for %s (expires %s)", token_id, subject, expires_at.date())
    return token


def revoke_token(
    token_id: str,
    key_path: Path,
    *,
    db_path: Path | None = None,
) -> None:
    """Mark *token_id* as revoked in the audit DB.

    Raises ``KeyError`` if the token_id is not found.
    """
    _db = db_path or _token_db_path(key_path)
    if database_is_absent(_db):  # no token was ever issued with this key
        raise KeyError(f"Token '{token_id}' not found in audit log")
    conn = _get_conn(_db)
    try:
        cur = conn.execute(
            "UPDATE token_audit SET revoked = 1 WHERE token_id = ?", (token_id,)
        )
        conn.commit()
        if cur.rowcount == 0:
            raise KeyError(f"Token '{token_id}' not found in audit log")
    finally:
        conn.close()
    logger.info("Revoked offline token %s", token_id)


@overload
def verify_offline_token(
    token: str,
    key_path: Path,
    *,
    db_path: Path | None = ...,
    return_token_id: Literal[False] = ...,
) -> AuthContext: ...


@overload
def verify_offline_token(
    token: str,
    key_path: Path,
    *,
    db_path: Path | None = ...,
    return_token_id: Literal[True],
) -> tuple[AuthContext, str]: ...


def verify_offline_token(
    token: str,
    key_path: Path,
    *,
    db_path: Path | None = None,
    return_token_id: bool = False,
) -> AuthContext | tuple[AuthContext, str]:
    """Validate *token* signed by the ed25519 key at *key_path*.

    Checks:
    - ed25519 signature (via public key derived from private key or .pub file)
    - expiry (``exp`` claim)
    - not revoked in the audit DB beside the key (the server registry's
      revocations are checked by the caller, ``auth._try_offline_token``)

    Returns AuthContext on success — or ``(AuthContext, jti)`` when
    *return_token_id* is true, so the caller can look the token up in the
    server registry; raises ``jwt.exceptions.PyJWTError`` or
    ``PermissionError`` on failure.
    """
    pub_key = _load_public_key(key_path)

    try:
        payload = jwt.decode(
            token,
            pub_key,
            algorithms=[_ALGORITHM],
            options={"require": ["exp", "sub", "jti"]},
        )
    except jwt.ExpiredSignatureError:
        raise jwt.ExpiredSignatureError("Offline token has expired")
    except jwt.exceptions.PyJWTError:
        raise

    token_id: str = payload["jti"]

    # Check revocation
    _db = db_path or _token_db_path(key_path)
    conn = _get_conn(_db)
    try:
        row = conn.execute(
            "SELECT revoked FROM token_audit WHERE token_id = ?", (token_id,)
        ).fetchone()
    finally:
        conn.close()

    if row is not None and int(row["revoked"]):
        raise PermissionError(f"Offline token '{token_id}' has been revoked")

    subject: str = payload.get("sub", "")
    raw_roles: object = payload.get("nova_roles") or payload.get("roles") or []
    roles: list[str] = list(raw_roles) if isinstance(raw_roles, list) else []
    # A token minted with roles carries its whole grant; a role-less one (a
    # service account, ADR-0178 I3) takes its roles from bindings.
    #
    # ADR-0246 step-up (owner decision A12): an offline token is a bearer
    # credential for days, so its freshness is its issue time and the step-up
    # gate applies to it. Only a role-less service-account token (subject
    # ``svc:<name>``) stays exempt (auth_time None) so automation keeps working.
    # A role-less token for any other subject inherits that subject's roles —
    # an admin's, possibly — so it is gated like a role-bearing one. A gated
    # token without a usable ``iat`` is never fresh: 0.0, so step-up refuses it.
    from novafabric.server.workspace_store import SERVICE_ACCOUNT_SUBJECT_PREFIX

    auth_time: float | None = None
    if roles or not subject.startswith(SERVICE_ACCOUNT_SUBJECT_PREFIX):
        issued_at = numeric_date(payload.get("iat"))
        auth_time = issued_at if issued_at is not None else 0.0
    ctx = AuthContext(
        subject=subject,
        roles=roles,
        auth_time=auth_time,
        inherits_subject_roles=not roles,
    )
    if return_token_id:
        return ctx, token_id
    return ctx


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _load_private_key(key_path: Path) -> Ed25519PrivateKey:
    pem = read_regular_bytes(key_path)
    if b"-----BEGIN PUBLIC KEY-----" in pem:
        raise OfflineKeyError(
            f"{key_path} holds a public key; issuing a token needs the private key "
            f"(the file generate_keypair wrote next to {key_path.stem}.pub)"
        )
    key = load_pem_private_key(pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError(f"Expected ed25519 private key, got {type(key).__name__}")
    return key


def _load_public_key(key_path: Path) -> Ed25519PublicKey:
    """Load the ed25519 public key.

    If *key_path* is the private key path, derives the public key from it.
    If *key_path*.with_suffix('.pub') exists, loads from that file instead.
    """
    pub_path = key_path.with_suffix(".pub")
    if pub_path.exists():
        raw = load_pem_public_key(read_regular_bytes(pub_path))
        if not isinstance(raw, Ed25519PublicKey):
            raise TypeError(f"Expected ed25519 public key, got {type(raw).__name__}")
        return raw
    # Fall back to deriving from private key
    return _load_private_key(key_path).public_key()
