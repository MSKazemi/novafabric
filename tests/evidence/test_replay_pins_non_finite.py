"""A non-finite temperature or top_p never reaches the signed determinism certificate.

``json.loads`` reads ``NaN``, ``Infinity`` and ``-Infinity`` from
``model-calls.jsonl``; ``_number_pin`` accepted them as numbers, and the DSSE
payload (``json.dumps``) then carried a bare ``NaN`` token. That is not JSON
(RFC 8259): a strict verifier cannot parse the certificate it is asked to trust.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.evidence.replay_attestation import (
    ReplayAttestation,
    attest_replay,
    pinned_block_from_capsule,
)


def _capsule(tmp_path: Path, raw_calls: str) -> Path:
    capsule = tmp_path / "run"
    capsule.mkdir(parents=True)
    (capsule / "model-calls.jsonl").write_text(raw_calls)
    (capsule / "env.lock").write_text(yaml.dump({"mode": "deterministic"}))
    return capsule


def _call(temperature: str, top_p: str = "1.0") -> str:
    # Written by hand so the bare NaN / Infinity tokens are exactly what a buggy
    # or hostile writer puts in the stream.
    return (
        '{"gen_ai.request.model": "m", "gen_ai.request.seed": 1, '
        f'"gen_ai.request.temperature": {temperature}, "gen_ai.request.top_p": {top_p}}}\n'
    )


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_temperature_is_recorded_as_missing(tmp_path: Path, token: str) -> None:
    pinned = pinned_block_from_capsule(_capsule(tmp_path, _call(token)))
    assert pinned.model.temperature is None


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_top_p_is_recorded_as_missing(tmp_path: Path, token: str) -> None:
    pinned = pinned_block_from_capsule(_capsule(tmp_path, _call("0.0", token)))
    assert pinned.model.top_p is None


def test_an_integer_too_large_for_a_float_is_recorded_as_missing(tmp_path: Path) -> None:
    pinned = pinned_block_from_capsule(_capsule(tmp_path, _call("1" + "0" * 400)))
    assert pinned.model.temperature is None


def test_finite_values_are_kept(tmp_path: Path) -> None:
    pinned = pinned_block_from_capsule(_capsule(tmp_path, _call("0.7", "0.9")))
    assert (pinned.model.temperature, pinned.model.top_p) == (0.7, 0.9)
    zero = pinned_block_from_capsule(_capsule(tmp_path / "z", _call("0", "1")))
    assert (zero.model.temperature, zero.model.top_p) == (0.0, 1.0)


class _Signer:
    keyid = "test"

    def sign(self, data: bytes) -> bytes:
        return b"sig"


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-JSON constant {token!r} in the signed payload")


def test_the_signed_payload_is_strict_json(tmp_path: Path) -> None:
    pinned = pinned_block_from_capsule(_capsule(tmp_path, _call("NaN", "Infinity")))
    attestation = ReplayAttestation(
        run_id="run",
        capsule_hash="sha256:" + "ab" * 32,
        replayed_at="2026-12-11T00:00:00+00:00",
        replay_mode="exact",
        outcome_digest="sha256:" + "cd" * 32,
        match="not-compared",
        determinism_class="NON_DETERMINISTIC",
        pinned=pinned,
    )
    envelope = attest_replay(attestation, _Signer())
    payload = base64.b64decode(envelope["payload"]).decode()
    statement = json.loads(payload, parse_constant=_reject_constant)
    model = statement["predicate"]["pinned"]["model"]
    assert "temperature" not in model and "top_p" not in model
