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
"""Multi-region log sovereignty — jurisdiction site-seals + residency policy.

Implements the pure-code core of ADR-0077 (Multi-Region Log Sovereignty for
Jurisdictional Data Residency). Both parts run offline with no infrastructure:

**Jurisdiction-designated key signature (ADR-0077 §3).**
:func:`verify_site_seal` verifies a seal's signature under the public key
*registered for the jurisdiction the seal declares* — so a seal that declares
``EU`` but was made with any other key is rejected. A ``True`` result means only
that the holder of the registered key signed this ``(jurisdiction, content_digest)``
pair. It is a signed claim, **not evidence of physical data residency**: the data,
ciphertext, backups or replicas may still be stored, read or processed elsewhere.
The verifier does not hash any data either; the caller must compare
``content_digest`` with a digest it computes from the bytes it holds.

**Read-side policy decision (ADR-0077 §2).** :func:`check_cross_jurisdiction_read`
denies a cross-jurisdiction read unless the :class:`ResidencyPolicy` explicitly
grants it. Same-jurisdiction reads are always allowed; the grant is directional.
It returns a decision and nothing else: only callers that ask and obey it are
restricted.

Not in this module: placement of writes (see
:mod:`novafabric.object_capsule_store.jurisdiction_router`), infrastructure access
restrictions, and any independent evidence of where data physically is. The
capture-time jurisdiction field and the jurisdiction-scoped lineage traversal
filter (ADR-0077 §4) are future design. The assurance levels are set out in
``docs/ops/data-residency.md``.
"""

from __future__ import annotations

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, Field

# Domain separation: the byte prefix a site-seal signature covers, so a signature
# minted here can never be confused with any other Ed25519 signature in the system.
_SEAL_CONTEXT = b"novafabric.sovereignty.site-seal.v1\x00"


class SiteSeal(BaseModel):
    """A signed jurisdiction claim over a digest.

    ``jurisdiction`` is the region the signer *declares* (e.g. ``"EU"``).
    ``signature`` is an Ed25519 signature, by the key designated for that
    jurisdiction, over the domain-separated ``(jurisdiction, content_digest)``
    tuple. It records no location, time or storage system.
    """

    jurisdiction: str
    content_digest: str
    signature: bytes


class ResidencyPolicy(BaseModel):
    """Which cross-jurisdiction reads are permitted.

    ``allow_cross_read`` maps a *data* jurisdiction to the list of *reader*
    jurisdictions permitted to read that data. The grant is directional: listing
    ``CH`` under ``EU`` lets a CH reader read EU data, not the reverse.

    This is a read-side decision table only. Despite the name, it does not place,
    move or locate data and does not restrict access made outside the code paths
    that consult it.
    """

    allow_cross_read: dict[str, list[str]] = Field(default_factory=dict)


class ReadDecision(BaseModel):
    """Outcome of a residency check."""

    allowed: bool
    cross_jurisdiction: bool
    reason: str


def _seal_message(jurisdiction: str, content_digest: str) -> bytes:
    return _SEAL_CONTEXT + jurisdiction.encode("utf-8") + b"\x00" + content_digest.encode("utf-8")


def issue_site_seal(
    jurisdiction_key: Ed25519PrivateKey,
    *,
    jurisdiction: str,
    content_digest: str,
) -> SiteSeal:
    """Sign ``content_digest`` and a declared ``jurisdiction`` with a site-seal key.

    Raises :class:`ValueError` if ``jurisdiction`` or ``content_digest`` is empty —
    a seal with no declared jurisdiction or no digest claims nothing.
    """
    if not jurisdiction:
        raise ValueError("jurisdiction is required for a site-seal")
    if not content_digest:
        raise ValueError("content_digest is required for a site-seal")
    signature = jurisdiction_key.sign(_seal_message(jurisdiction, content_digest))
    return SiteSeal(
        jurisdiction=jurisdiction,
        content_digest=content_digest,
        signature=signature,
    )


def verify_site_seal(
    seal: SiteSeal,
    *,
    jurisdiction_pubkeys: dict[str, bytes],
) -> bool:
    """Verify a site-seal against the key registered for the jurisdiction it declares.

    Returns ``True`` only if the declared jurisdiction has a registered public key
    *and* the seal's signature verifies under that key over its
    ``(jurisdiction, content_digest)`` tuple. A seal made with a key other than the
    registered one, a tampered digest, or an unknown jurisdiction all return
    ``False``. Never raises — a verification failure is a ``False``, not an exception.

    ``True`` authenticates the claim, not the location: it says nothing about where
    the data behind ``content_digest`` is stored, copied or processed.
    """
    raw = jurisdiction_pubkeys.get(seal.jurisdiction)
    if raw is None:
        return False
    if isinstance(raw, (bytearray, memoryview)):
        # ``from_public_bytes`` accepts only ``bytes``: a bytes-like registered key
        # raised TypeError and so read as False. It is the same key; normalise it.
        raw = bytes(raw)
    try:
        pubkey = Ed25519PublicKey.from_public_bytes(raw)
        pubkey.verify(seal.signature, _seal_message(seal.jurisdiction, seal.content_digest))
    except (InvalidSignature, ValueError, TypeError):
        # TypeError: a registered key that is not bytes (e.g. a hex or base64
        # string read from a config file) used to escape, contradicting "never
        # raises". It verifies nothing, so it is a False like any other failure.
        return False
    return True


def check_cross_jurisdiction_read(
    capsule_jurisdiction: str,
    reader_jurisdiction: str,
    policy: ResidencyPolicy,
) -> ReadDecision:
    """Decide whether ``reader_jurisdiction`` may read ``capsule_jurisdiction`` data.

    Same-jurisdiction reads are always allowed. A cross-border read is allowed only
    when ``policy.allow_cross_read[capsule_jurisdiction]`` lists the reader.
    """
    if capsule_jurisdiction == reader_jurisdiction:
        return ReadDecision(
            allowed=True,
            cross_jurisdiction=False,
            reason="same-jurisdiction read",
        )
    granted = reader_jurisdiction in policy.allow_cross_read.get(capsule_jurisdiction, [])
    return ReadDecision(
        allowed=granted,
        cross_jurisdiction=True,
        reason=(
            f"cross-jurisdiction read {capsule_jurisdiction}->{reader_jurisdiction} "
            + ("granted by residency policy" if granted else "denied: no federation grant")
        ),
    )
