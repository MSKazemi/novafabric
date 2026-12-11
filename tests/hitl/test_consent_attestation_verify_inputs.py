"""A23 for ``verify_consent_attestation``: never "ok" for what it did not check.

``build_consent_statement`` refuses to attest no receipts or a capsule with no
``run_id``, but the verifier accepted a signed statement of either shape:

* ``consents: []`` (with a matching set digest and no subjects) passed every
  check and came back ``ok`` while verifying zero receipts;
* a statement without ``run_id`` checked against a capsule without one passed
  the ``run_id`` check, because ``None == None``;
* a ``subject`` that was ``null`` raised ``TypeError`` instead of failing.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.evidence.intoto import dsse_sign
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.hitl.consent_attestation import (
    attest_consents,
    build_consent_statement,
    consent_set_digest,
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


def _verify(env: dict[str, Any], data: dict[str, Any], pub: Path) -> Any:
    return verify_consent_attestation(env, data, public_pem=pub.read_bytes())


def _failed(result: Any) -> set[str]:
    return {c.name for c in result.checks if not c.ok}


def _sign(statement: dict[str, Any], key: Path) -> dict[str, Any]:
    env: dict[str, Any] = dsse_sign(statement, LocalSigner(key))
    return env


def test_a_genuine_attestation_still_verifies_ok(keys: tuple[Path, Path]) -> None:
    data = _doc()
    env = attest_consents(data, LocalSigner(keys[0]), attested_at="2026-10-02T00:00:00Z")
    assert _verify(env, data, keys[1]).status == "ok"


def test_a_signed_statement_covering_no_receipt_is_invalid(keys: tuple[Path, Path]) -> None:
    st = build_consent_statement(_doc())
    st["predicate"]["consents"] = []
    st["predicate"]["consent_set_digest"] = consent_set_digest([])
    st["subject"] = []
    result = _verify(_sign(st, keys[0]), _doc(), keys[1])
    assert result.status == "invalid"
    assert "predicate" in _failed(result)


def test_empty_attestation_against_a_capsule_without_consents_is_invalid(
    keys: tuple[Path, Path],
) -> None:
    capsule = _doc()
    capsule["facets"]["conversation"]["consent"] = []
    st = build_consent_statement(_doc())
    st["predicate"]["consents"] = []
    st["predicate"]["consent_set_digest"] = consent_set_digest([])
    st["subject"] = []
    result = _verify(_sign(st, keys[0]), capsule, keys[1])
    assert result.status == "invalid"


def test_missing_run_id_on_both_sides_is_invalid(keys: tuple[Path, Path]) -> None:
    st = build_consent_statement(_doc())
    del st["predicate"]["run_id"]
    capsule = copy.deepcopy(_doc())
    del capsule["run_id"]
    result = _verify(_sign(st, keys[0]), capsule, keys[1])
    assert result.status == "invalid"
    assert "run_id" in _failed(result)


@pytest.mark.parametrize("bad", ["", None, 7])
def test_a_run_id_that_is_not_a_non_empty_string_is_invalid(
    keys: tuple[Path, Path], bad: object
) -> None:
    st = build_consent_statement(_doc())
    st["predicate"]["run_id"] = bad
    capsule = copy.deepcopy(_doc())
    capsule["run_id"] = bad
    result = _verify(_sign(st, keys[0]), capsule, keys[1])
    assert result.status == "invalid"
    assert "run_id" in _failed(result)


@pytest.mark.parametrize("subject", [None, {"name": "x"}, "consent/x"])
def test_a_subject_that_is_not_a_list_fails_instead_of_raising(
    keys: tuple[Path, Path], subject: object
) -> None:
    st = build_consent_statement(_doc())
    st["subject"] = subject
    result = _verify(_sign(st, keys[0]), _doc(), keys[1])
    assert result.status == "invalid"
    assert "subjects" in _failed(result)


def test_a_subject_digest_that_is_not_a_mapping_fails_instead_of_raising(
    keys: tuple[Path, Path],
) -> None:
    st = build_consent_statement(_doc())
    st["subject"][0]["digest"] = ["sha256", "0" * 64]
    result = _verify(_sign(st, keys[0]), _doc(), keys[1])
    assert result.status == "invalid"
    assert "subjects" in _failed(result)
