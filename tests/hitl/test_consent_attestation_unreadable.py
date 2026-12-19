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

"""Consent attestation over a capsule holding an unreadable file.

The capsule Merkle root is computed over every file. ``build_consent_statement``
and ``verify_consent_attestation`` caught only ``CapsuleEntryError`` around it,
so an unreadable file (``PermissionError``) escaped as a traceback from
``nova consent attest`` and ``nova consent verify-attestation``. Now attesting is
refused with ``ConsentAttestationError`` and verifying records a failed
``capsule_merkle_root`` check (``invalid``, never ``ok`` or ``stale``). Neither
message carries the capsule's absolute path. A signed payload that is JSON but
not an object is ``invalid`` too, not an ``AttributeError``.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml

import novafabric.hitl.consent_attestation as consent_attestation
from novafabric.evidence.intoto import DSSE_PAYLOAD_TYPE, dsse_sign_payload
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.hitl.consent_attestation import (
    ConsentAttestationError,
    attest_consents,
    verify_consent_attestation,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "conversation" / "p3-accountability-capsule.json"


@pytest.fixture
def keys(tmp_path: Path) -> tuple[Path, Path]:
    return generate_keypair(tmp_path / "keys")


def _doc() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text())
    return data


def _capsule_dir(tmp_path: Path, data: dict[str, Any]) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir(exist_ok=True)
    (cap / "capsule.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    return cap


def _attest(data: dict[str, Any], key: Path, cap: Path | None) -> dict[str, Any]:
    return attest_consents(
        data, LocalSigner(key), capsule_dir=cap, attested_at="2026-10-02T00:00:00Z"
    )


def _verify(env: dict[str, Any], data: dict[str, Any], pub: Path, cap: Path | None) -> Any:
    return verify_consent_attestation(env, data, public_pem=pub.read_bytes(), capsule_dir=cap)


def _denied(path: Path) -> PermissionError:
    return PermissionError(errno.EACCES, "Permission denied", str(path))


def test_attest_refuses_an_unreadable_capsule_file(
    tmp_path: Path, keys: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _doc()
    cap = _capsule_dir(tmp_path, data)

    def _root(*_args: object, **_kwargs: object) -> str:
        raise _denied(cap / "trace.jsonl")

    monkeypatch.setattr(consent_attestation, "capsule_root", _root)
    with pytest.raises(ConsentAttestationError) as info:
        _attest(data, keys[0], cap)
    message = str(info.value)
    assert "trace.jsonl: Permission denied" in message
    assert "refusing to attest" in message
    assert str(tmp_path) not in message


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs POSIX permissions that apply to the current user",
)
def test_attest_refuses_a_file_it_really_cannot_read(
    tmp_path: Path, keys: tuple[Path, Path]
) -> None:
    """No patched seam: the file mode alone makes the read fail."""
    data = _doc()
    cap = _capsule_dir(tmp_path, data)
    trace = cap / "trace.jsonl"
    trace.write_text("{}\n")
    trace.chmod(0)
    try:
        with pytest.raises(ConsentAttestationError) as info:
            _attest(data, keys[0], cap)
    finally:
        trace.chmod(0o600)
    message = str(info.value)
    assert "trace.jsonl: Permission denied" in message
    assert "refusing to attest" in message
    assert str(tmp_path) not in message


def test_verify_fails_closed_on_an_unreadable_capsule_file(
    tmp_path: Path, keys: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _doc()
    cap = _capsule_dir(tmp_path, data)
    env = _attest(data, keys[0], cap)

    def _matches(*_args: object, **_kwargs: object) -> bool:
        raise _denied(cap / "trace.jsonl")

    monkeypatch.setattr(consent_attestation, "_root_matches", _matches)
    result = _verify(env, data, keys[1], cap)
    assert result.status == "invalid", result.to_dict()
    assert result.capsule_root_matches is None
    failed = [c for c in result.checks if not c.ok]
    assert [c.name for c in failed] == ["capsule_merkle_root"]
    assert "trace.jsonl: Permission denied" in failed[0].detail
    assert str(tmp_path) not in failed[0].detail


def test_verify_without_a_capsule_dir_is_unaffected(keys: tuple[Path, Path]) -> None:
    """Edge: no capsule_dir, no root check -- the roundtrip stays ok."""
    data = _doc()
    env = _attest(data, keys[0], None)
    result = _verify(env, data, keys[1], None)
    assert result.status == "ok", result.to_dict()
    assert result.capsule_root_matches is None


def test_readable_capsule_still_roundtrips(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    data = _doc()
    cap = _capsule_dir(tmp_path, data)
    result = _verify(_attest(data, keys[0], cap), data, keys[1], cap)
    assert result.status == "ok", result.to_dict()
    assert result.capsule_root_matches is True


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root reads a mode-000 file, so the permission check cannot fail",
)
def test_real_mode_000_file_fails_verification(tmp_path: Path, keys: tuple[Path, Path]) -> None:
    data = _doc()
    cap = _capsule_dir(tmp_path, data)
    extra = cap / "trace.jsonl"
    extra.write_text("{}\n")
    env = _attest(data, keys[0], cap)
    extra.chmod(0)
    try:
        result = _verify(env, data, keys[1], cap)
        with pytest.raises(ConsentAttestationError):
            _attest(data, keys[0], cap)
    finally:
        extra.chmod(0o600)
    assert result.status == "invalid", result.to_dict()
    assert "capsule_merkle_root" in {c.name for c in result.checks if not c.ok}


@pytest.mark.parametrize("payload", [b"[]", b'"a string"', b"42"])
def test_signed_non_object_payload_is_invalid(keys: tuple[Path, Path], payload: bytes) -> None:
    env = dsse_sign_payload(payload, DSSE_PAYLOAD_TYPE, LocalSigner(keys[0]))
    result = _verify(env, _doc(), keys[1], None)
    assert result.status == "invalid", result.to_dict()
    assert "statement" in {c.name for c in result.checks if not c.ok}
