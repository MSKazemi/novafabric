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
"""ADR-0077 — jurisdiction site-seals + residency policy.

Three load-bearing properties:

* **Jurisdiction-designated key signature.** A seal declaring ``jurisdiction=EU``
  verifies only under the key registered for ``EU``; one made with a different key
  is rejected.
* **Read-side decision.** A cross-jurisdiction read is denied unless the federation
  policy explicitly grants that border.
* **No residency claim.** A valid seal says nothing about where the bytes are, and
  no verifier output says otherwise.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from novafabric.compliance.sovereignty import (
    ResidencyPolicy,
    check_cross_jurisdiction_read,
    issue_site_seal,
    verify_site_seal,
)

DIGEST = "sha256:" + "a" * 64


def _key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def _pub(k: Ed25519PrivateKey) -> bytes:
    return k.public_key().public_bytes_raw()


class TestSiteSeal:
    def test_valid_jurisdiction_seal_verifies(self) -> None:
        eu = _key()
        seal = issue_site_seal(eu, jurisdiction="EU", content_digest=DIGEST)
        assert verify_site_seal(seal, jurisdiction_pubkeys={"EU": _pub(eu)}) is True

    def test_forged_jurisdiction_claim_is_rejected(self) -> None:
        # Claims EU but sealed with the US key; verified against the real EU key → reject.
        us = _key()
        seal = issue_site_seal(us, jurisdiction="EU", content_digest=DIGEST)
        real_eu = _key()
        assert verify_site_seal(seal, jurisdiction_pubkeys={"EU": _pub(real_eu)}) is False

    def test_unknown_jurisdiction_is_rejected(self) -> None:
        eu = _key()
        seal = issue_site_seal(eu, jurisdiction="EU", content_digest=DIGEST)
        assert verify_site_seal(seal, jurisdiction_pubkeys={"US": _pub(_key())}) is False

    def test_tampered_digest_is_rejected(self) -> None:
        eu = _key()
        seal = issue_site_seal(eu, jurisdiction="EU", content_digest=DIGEST)
        bad = seal.model_copy(update={"content_digest": "sha256:" + "b" * 64})
        assert verify_site_seal(bad, jurisdiction_pubkeys={"EU": _pub(eu)}) is False


class TestResidencyPolicy:
    def test_same_jurisdiction_read_allowed(self) -> None:
        policy = ResidencyPolicy()
        assert check_cross_jurisdiction_read("EU", "EU", policy).allowed is True

    def test_cross_read_denied_by_default(self) -> None:
        policy = ResidencyPolicy()
        decision = check_cross_jurisdiction_read("EU", "US", policy)
        assert decision.allowed is False
        assert decision.cross_jurisdiction is True

    def test_cross_read_allowed_when_policy_grants(self) -> None:
        policy = ResidencyPolicy(allow_cross_read={"EU": ["CH"]})
        assert check_cross_jurisdiction_read("EU", "CH", policy).allowed is True
        assert check_cross_jurisdiction_read("EU", "US", policy).allowed is False

    def test_grant_is_directional(self) -> None:
        # EU permitting CH to read EU data does NOT permit EU to read CH data.
        policy = ResidencyPolicy(allow_cross_read={"EU": ["CH"]})
        assert check_cross_jurisdiction_read("CH", "EU", policy).allowed is False


def test_issue_and_verify_round_trip_multi_jurisdiction() -> None:
    eu, us = _key(), _key()
    pubs = {"EU": _pub(eu), "US": _pub(us)}
    eu_seal = issue_site_seal(eu, jurisdiction="EU", content_digest=DIGEST)
    us_seal = issue_site_seal(us, jurisdiction="US", content_digest=DIGEST)
    assert verify_site_seal(eu_seal, jurisdiction_pubkeys=pubs) is True
    assert verify_site_seal(us_seal, jurisdiction_pubkeys=pubs) is True
    # A US capsule cannot masquerade as EU even with both keys registered.
    forged = issue_site_seal(us, jurisdiction="EU", content_digest=DIGEST)
    assert verify_site_seal(forged, jurisdiction_pubkeys=pubs) is False


def test_valid_eu_seal_does_not_evidence_where_the_bytes_are(tmp_path: Path) -> None:
    payload = b"capsule bytes holding EU data"
    eu_copy = tmp_path / "eu-region" / "capsule.bin"
    us_copy = tmp_path / "us-region" / "capsule.bin"
    for copy in (eu_copy, us_copy):
        copy.parent.mkdir()
        copy.write_bytes(payload)

    eu = _key()
    digest = "sha256:" + hashlib.sha256(eu_copy.read_bytes()).hexdigest()
    seal = issue_site_seal(eu, jurisdiction="EU", content_digest=digest)
    verified = verify_site_seal(seal, jurisdiction_pubkeys={"EU": _pub(eu)})

    # The seal verifies, and its digest matches the copy outside the EU just as well.
    assert verified is True
    assert seal.content_digest == "sha256:" + hashlib.sha256(us_copy.read_bytes()).hexdigest()

    # The read policy denies the cross-jurisdiction read; it cannot reach the other copy.
    decision = check_cross_jurisdiction_read("EU", "US", ResidencyPolicy())
    assert decision.allowed is False
    assert us_copy.read_bytes() == payload

    # No output claims residency: the verifier returns a bare bool, the seal carries
    # no location field, and the decision text speaks only of the read.
    assert type(verified) is bool
    assert set(type(seal).model_fields) == {"jurisdiction", "content_digest", "signature"}
    assert set(type(decision).model_fields) == {"allowed", "cross_jurisdiction", "reason"}
    over_claim = re.compile(r"proof|proven|proves|resides|located|stored|compliant|sovereign", re.I)
    for reader in ("EU", "US"):
        reason = check_cross_jurisdiction_read("EU", reader, ResidencyPolicy()).reason
        assert not over_claim.search(reason), reason


def test_issue_requires_a_jurisdiction() -> None:
    with pytest.raises(ValueError):
        issue_site_seal(_key(), jurisdiction="", content_digest=DIGEST)
