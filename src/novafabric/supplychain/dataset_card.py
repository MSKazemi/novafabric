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

"""Signed dataset provenance cards (NF-058, ADR-0105).

A dataset provenance card records a dataset's ``source``, ``version``, content ``hash``,
and **transform history** as a first-class, signed artifact that feeds both the AI-BOM
(NF-056) and the SLSA-for-ML attestation (NF-057). Each ``transformHistory`` entry
references a content-addressed operation digest (the ADR-0090/0109 signed transform
facet that produced the derivation) — **never** raw values, prompts, or cell contents
(I-4). The card is Ed25519-signed reusing the existing NovaSeal/Evidence-Bundle keyring
path (`novafabric.trust.keyring`) — no new crypto dependency; the signature is taken over
the canonical-JSON card body *excluding* the signature block, so an unsigned card is not
evidence.

Validates against ``schemas/features/dataset-provenance-card-v0.schema.json``.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field

from novafabric._capsule_fs import read_required_capsule_member
from novafabric.compliance.export._seal_guard import sealed_export
from novafabric.trust.keyring import sign_payload, verify_sig

CARD_SCHEMA_VERSION = "dataset-provenance-card/1"

# Lineage edge types that represent a dataset derivation (contribute a transform entry).
_DERIVATION_EDGE_TYPES = {"produced_by", "transformed", "derived", "consumed"}

#: A full SHA-256 digest, the schema's DigestMap.sha256 (bare lowercase hex).
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


class DatasetCardError(ValueError):
    """A card input is malformed — e.g. a truncated content hash (L32).

    Raised before anything is built or signed: a signature over a digest that
    identifies nothing is not evidence.
    """


def normalize_sha256(value: str, *, field: str) -> str:
    """Return the bare lowercase hex of a full SHA-256 given as hex or ``sha256:<hex>``.

    Raises:
        DatasetCardError: *value* is not exactly 64 hex digits after the optional
            ``sha256:`` prefix (truncated, padded, another algorithm, empty).
    """
    hex_part = value.strip()
    if hex_part[:7].lower() == "sha256:":
        hex_part = hex_part[7:]
    hex_part = hex_part.lower()
    if not _SHA256_HEX.fullmatch(hex_part):
        raise DatasetCardError(
            f"{field} must be a full SHA-256 digest — 64 hex digits, optionally "
            f"prefixed 'sha256:' — got {value!r} ({len(hex_part)} characters after the prefix)"
        )
    return hex_part


class _Camel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class Source(_Camel):
    uri: str
    retrieved_at: str | None = Field(default=None, alias="retrievedAt")


class DigestMap(_Camel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Transform(_Camel):
    op: str
    signed_op_digest: str = Field(alias="signedOpDigest")
    op_type: str | None = Field(default=None, alias="opType")
    produced_edge: str | None = Field(default=None, alias="producedEdge")


class BoundTo(_Camel):
    registry_digest: str = Field(alias="registryDigest")
    capsule_digest: str | None = Field(default=None, alias="capsuleDigest")


class Signature(_Camel):
    keyid: str
    alg: str = "ed25519"
    sig: str


class DatasetProvenanceCard(_Camel):
    """A dataset provenance card (NF-058). ``signature`` is ``None`` until signed."""

    schema_version: str = Field(default=CARD_SCHEMA_VERSION, alias="schemaVersion")
    asset: str
    source: Source
    version: str
    hash: DigestMap
    license: str | None = None
    tlp: str | None = None
    transform_history: list[Transform] = Field(default_factory=list, alias="transformHistory")
    bound_to: BoundTo | None = Field(default=None, alias="boundTo")
    signature: Signature | None = None

    def to_json_dict(self) -> dict[str, Any]:
        """Schema-shaped (camelCase) dict, dropping unset optionals."""
        return self.model_dump(by_alias=True, exclude_none=True)


def _content_hash(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def canonical_card_bytes(card: DatasetProvenanceCard) -> bytes:
    """Canonical-JSON bytes of *card* excluding its signature block (signing input)."""
    body = card.to_json_dict()
    body.pop("signature", None)
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


@sealed_export()
def transforms_from_capsule(
    capsule_dir: str | Path, *, require_every_line: bool = False
) -> list[Transform]:
    """Derive a transform history from a capsule's ``lineage.jsonl`` derivation edges.

    Each derivation edge becomes a :class:`Transform` whose ``signedOpDigest`` is the
    content hash of the (canonicalized) edge record — a content-addressed reference to
    the recorded operation. Only metadata (op type, edge id) is copied; never values.

    A line that is not a JSON object is skipped, unless *require_every_line* is set.

    Raises:
        DatasetCardError: *require_every_line* is set and a line could not be read, so
            the history would be shorter than what the capsule recorded.
    """
    capsule_dir = Path(capsule_dir)
    transforms: list[Transform] = []
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    lineage_text = read_required_capsule_member(
        capsule_dir / "lineage.jsonl", operation="dataset card"
    )
    if lineage_text is None:
        return transforms
    unreadable: list[int] = []
    # "\n" only: str.splitlines would cut a record at a U+2028 in a string.
    for number, line in enumerate(lineage_text.split("\n"), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            edge: Any = json.loads(line)
        except (ValueError, RecursionError):
            unreadable.append(number)
            continue
        # A line that is valid JSON but not an object (an array, a string) is as
        # malformed as one that is not JSON: skip it. It used to raise
        # AttributeError on ``edge.get`` and end the command in a traceback.
        if not isinstance(edge, dict):
            unreadable.append(number)
            continue
        edge_type = str(edge.get("edge_type", ""))
        if edge_type not in _DERIVATION_EDGE_TYPES:
            continue
        digest = _content_hash(
            json.dumps(edge, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        transforms.append(
            Transform(
                op=edge_type,
                signedOpDigest=digest,
                opType=str(edge.get("op_type")) if edge.get("op_type") else None,
                producedEdge=str(edge.get("edge_id")) if edge.get("edge_id") else None,
            )
        )
    if require_every_line and unreadable:
        raise DatasetCardError(
            f"lineage.jsonl has {len(unreadable)} line(s) that are not a JSON object "
            f"(first: line {unreadable[0]}), so the transform history would be incomplete "
            "— nothing is built or signed."
        )
    return transforms


def build_card(
    *,
    asset: str,
    source_uri: str,
    version: str,
    dataset_hash: str,
    retrieved_at: str | None = None,
    license: str | None = None,
    tlp: str | None = None,
    transforms: list[Transform] | None = None,
    registry_digest: str | None = None,
    capsule_digest: str | None = None,
) -> DatasetProvenanceCard:
    """Build an **unsigned** dataset provenance card (NF-058).

    Raises:
        DatasetCardError: *dataset_hash*, *registry_digest* or *capsule_digest* is not
            a full SHA-256 (L32: a truncated hash used to be signed into the card).
    """
    content_hex = normalize_sha256(dataset_hash, field="dataset hash (--hash)")
    bound: BoundTo | None = None
    if registry_digest is not None:
        registry_hex = normalize_sha256(registry_digest, field="registry digest")
        capsule_hex = (
            normalize_sha256(capsule_digest, field="capsule digest") if capsule_digest else None
        )
        bound = BoundTo(
            registryDigest="sha256:" + registry_hex,
            capsuleDigest="sha256:" + capsule_hex if capsule_hex else None,
        )
    return DatasetProvenanceCard(
        asset=asset,
        source=Source(uri=source_uri, retrievedAt=retrieved_at),
        version=version,
        hash=DigestMap(sha256=content_hex),
        license=license,
        tlp=tlp,
        transformHistory=transforms or [],
        boundTo=bound,
    )


def sign_card(
    card: DatasetProvenanceCard, private_key: Ed25519PrivateKey, keyid: str
) -> DatasetProvenanceCard:
    """Return a copy of *card* with an Ed25519 signature over its canonical body."""
    sig = sign_payload(private_key, canonical_card_bytes(card))
    signed = card.model_copy(deep=True)
    signed.signature = Signature(keyid=keyid, alg="ed25519", sig=sig)
    return signed


def verify_card(card: DatasetProvenanceCard, public_key: Ed25519PublicKey) -> bool:
    """True iff the card carries a signature that verifies over its canonical body."""
    if card.signature is None:
        return False
    return verify_sig(public_key, card.signature.sig, canonical_card_bytes(card))
