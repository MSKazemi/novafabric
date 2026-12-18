"""A record signed with a ``match`` of ``exact`` or ``semantic-match`` carries its comparison.

The signers (``sign_reperformance`` and ``attest_replay``) and the safety-case compiler
share one predicate, ``comparison_backs_match``. A record that claims a match without the
comparison is refused at signing, and one that is read later is not counted as support.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _bound_pair import bound_pair, faithful_result
from _fidelity_blocks import agreeing_rows, bound, real_faithful_block
from _measured_pair import capsule_hash, capsule_pair

from novafabric.evidence.comparison_support import comparison_backs_match
from novafabric.evidence.measured_outcome import UnsupportedEquivalenceError
from novafabric.evidence.reperformance import (
    NotAttestableError,
    ReperformanceAttestation,
    sign_reperformance,
)
from novafabric.evidence.replay_attestation import (
    PinnedBlock,
    PinnedEnv,
    PinnedModel,
    ReplayAttestation,
    attest_replay,
    from_reperformance,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

_D = "d" * 64
_BOUND = {"match": "semantic-match", "replay_mode": "mocked", "run_id": "run", "capsule_hash": _D}


def _facet(block: dict[str, Any]) -> dict[str, Any]:
    from novafabric.evidence.reperformance import _fidelity_facet
    facet = _fidelity_facet(faithful_result(block))
    assert facet is not None
    return facet


def _backed(tmp_path: Path, block: dict[str, Any] | None = None):
    """A semantic-match built from a real original and replay capsule, and the replay capsule."""
    original, replay = bound_pair(tmp_path)
    from novafabric.evidence.reperformance import build_reperformance_attestation

    result = faithful_result(block) if block is not None else faithful_result()
    built = build_reperformance_attestation(original, result, replay_capsule=replay)
    assert built.match == "semantic-match"
    return built, replay


@pytest.fixture()
def signer(tmp_path: Path) -> LocalSigner:
    priv, _ = generate_keypair(tmp_path / "keys")
    return LocalSigner(priv)


def _agreeing() -> dict[str, Any]:
    return agreeing_rows()


def _base(match: str, mode: str = "mocked", fidelity: Any = None) -> ReperformanceAttestation:
    return ReperformanceAttestation(
        run_id="run",
        capsule_hash=_D,
        replayed_at="2026-12-15T00:00:00Z",
        replay_mode=mode,
        outcome_digest=_D,
        match=match,  # type: ignore[arg-type]
        fidelity=fidelity,
    )


def _pinned() -> PinnedBlock:
    return PinnedBlock(
        model=PinnedModel(
            request_model="m", response_model="m", model_digest="sha256:" + "2c" * 32,
            seed=1, temperature=0.0, top_p=1.0,
        ),
        env=PinnedEnv(lock_mode="deterministic"),
    )


def _cert(match: str, mode: str = "mocked", fidelity: Any = None, cls: str = "NON_DETERMINISTIC"):
    return from_reperformance(
        _base(match, mode, fidelity), determinism_class=cls, pinned=_pinned()  # type: ignore[arg-type]
    )


# --- the shared predicate ------------------------------------------------------------


@pytest.mark.parametrize(
    ("predicate", "expected"),
    [
        ({"match": "semantic-match", "replay_mode": "mocked", "fidelity": _agreeing()}, False),
        ({**_BOUND, "fidelity": bound(_agreeing(), run_id="run", capsule_hash=_D)}, True),
        (
            {**_BOUND,
             "fidelity": bound(_facet(real_faithful_block()), run_id="run", capsule_hash=_D)},
            True,
        ),
        ({"match": "exact", "replay_mode": "mocked", "fidelity": _agreeing()}, False),
        ({"match": "semantic-match", "replay_mode": "exact", "fidelity": _agreeing()}, False),
        ({"match": "semantic-match", "replay_mode": "mocked"}, False),
        (
            {"match": "semantic-match", "replay_mode": "mocked",
             "fidelity": {"verdict": "faithful", "checks": []}},
            False,
        ),
    ],
)
def test_the_predicate(predicate: dict[str, Any], expected: bool) -> None:
    assert comparison_backs_match(predicate) is expected


# --- sign_reperformance --------------------------------------------------------------


@pytest.mark.parametrize(
    "attestation",
    [
        pytest.param(_base("exact", "exact"), id="exact"),
        pytest.param(_base("exact", "mocked", _agreeing()), id="exact-even-with-a-comparison"),
        pytest.param(_base("semantic-match", "mocked", None), id="semantic-match-no-comparison"),
        pytest.param(
            _base("semantic-match", "mocked", {"verdict": "faithful", "checks": []}),
            id="semantic-match-empty-faithful-block",
        ),
        pytest.param(_base("semantic-match", "forensic", _agreeing()), id="mode-compares-nothing"),
    ],
)
def test_sign_reperformance_refuses_a_match_without_its_comparison(
    attestation: ReperformanceAttestation, signer: LocalSigner
) -> None:
    with pytest.raises(NotAttestableError):
        sign_reperformance(attestation, signer)


@pytest.mark.parametrize(
    "attestation",
    [
        pytest.param(_base("exact", "exact"), id="exact"),
        pytest.param(_base("exact", "mocked", _agreeing()), id="exact-even-with-a-comparison"),
        pytest.param(_base("semantic-match", "mocked", None), id="semantic-match-no-comparison"),
        pytest.param(
            _base("semantic-match", "mocked", {"verdict": "faithful", "checks": []}),
            id="semantic-match-empty-faithful-block",
        ),
        pytest.param(_base("semantic-match", "forensic", _agreeing()), id="mode-compares-nothing"),
    ],
)
def test_the_comparison_refusal_fires_on_its_own(
    attestation: ReperformanceAttestation, signer: LocalSigner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal for a match with no comparison is the guard that stops these, not the binding check.

    The binding check refuses the same records ("carries no binding"), so the test above cannot tell
    which guard fired: with the comparison refusal removed it still passes. Here the binding check
    is stubbed to find no problem, so only the comparison refusal is left to refuse, and the message
    must be its own.
    """
    monkeypatch.setattr("novafabric.evidence.reperformance.binding_problems", lambda *a, **k: [])
    with pytest.raises(NotAttestableError, match="needs the comparison it rests on"):
        sign_reperformance(attestation, signer)


def test_the_stubbed_binding_check_does_not_make_a_backed_record_unsignable(
    tmp_path: Path, signer: LocalSigner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for the test above: a record that carries its comparison still signs with the stub."""
    built, replay = _backed(tmp_path)
    monkeypatch.setattr("novafabric.evidence.reperformance.binding_problems", lambda *a, **k: [])
    assert sign_reperformance(built, signer, replay_capsule=replay)["signatures"]


@pytest.mark.parametrize(
    "attestation",
    [
        pytest.param(_base("mismatch", "mocked"), id="mismatch"),
        pytest.param(_base("not-compared", "exact"), id="not-compared"),
    ],
)
def test_sign_reperformance_signs_what_it_can_stand_behind(
    attestation: ReperformanceAttestation, signer: LocalSigner
) -> None:
    assert sign_reperformance(attestation, signer)["signatures"]


def test_sign_reperformance_signs_a_bound_semantic_match(
    tmp_path: Path, signer: LocalSigner
) -> None:
    built, replay = _backed(tmp_path)
    assert sign_reperformance(built, signer, replay_capsule=replay)["signatures"]


# --- attest_replay -------------------------------------------------------------------


@pytest.mark.parametrize(
    "certificate",
    [
        pytest.param(_cert("exact", "exact"), id="exact-with-no-equivalence-class"),
        pytest.param(_cert("semantic-match", "mocked", None), id="semantic-match-no-comparison"),
        pytest.param(
            _cert("semantic-match", "mocked", {"verdict": "faithful", "checks": []}),
            id="semantic-match-empty-faithful-block",
        ),
    ],
)
def test_attest_replay_refuses_a_match_without_its_comparison(
    certificate: ReplayAttestation, signer: LocalSigner
) -> None:
    with pytest.raises(UnsupportedEquivalenceError):
        attest_replay(certificate, signer)


def test_attest_replay_signs_a_backed_semantic_match(tmp_path: Path, signer: LocalSigner) -> None:
    built, replay = _backed(tmp_path)
    certificate = from_reperformance(
        built, determinism_class="NON_DETERMINISTIC", pinned=_pinned()
    )
    assert attest_replay(certificate, signer, replay_capsule=replay)["signatures"]


def test_the_certificate_carries_the_comparison_of_its_base_record(tmp_path: Path) -> None:
    built, _ = _backed(tmp_path)
    certificate = from_reperformance(
        built, determinism_class="NON_DETERMINISTIC", pinned=_pinned()
    )
    assert certificate.fidelity == built.fidelity


def test_attest_replay_signs_exact_only_for_a_measured_bit_exact(
    tmp_path: Path, signer: LocalSigner
) -> None:
    from novafabric.evidence.measured_outcome import measure_comparison

    original, replay = capsule_pair(tmp_path)
    comparison = measure_comparison(original, replay)
    base = ReperformanceAttestation(
        run_id="01HXMEASUREDORIGINAL000000",
        capsule_hash=capsule_hash(original),
        replayed_at="2026-12-15T00:00:00Z",
        replay_mode="exact",
        outcome_digest=_D,
        match="not-compared",
    )
    cert = from_reperformance(
        base, determinism_class="BIT_EXACT", pinned=_pinned(), comparison=comparison
    ).model_copy(update={"match": "exact"})
    envelope = attest_replay(cert, signer, original_capsule=original, replay_capsule=replay)
    assert envelope["signatures"]


def test_a_signed_comparison_block_validates_against_the_schema_and_its_limits(
    tmp_path: Path,
) -> None:
    import json as _json

    from jsonschema import Draft202012Validator

    schema = _json.loads(
        (Path(__file__).resolve().parents[2] / "schemas" / "replay-attestation.schema.json")
        .read_text()
    )
    validator = Draft202012Validator(schema)
    built, _ = _backed(tmp_path)
    record = from_reperformance(
        built, determinism_class="NON_DETERMINISTIC", pinned=_pinned()
    ).to_record()
    assert not list(validator.iter_errors(record))
    too_many = {"verdict": "faithful", "checks": [["c", True, 1, 1]] * 65}
    over = {**record, "fidelity": too_many}
    assert list(validator.iter_errors(over))
    long_value = {"verdict": "faithful", "checks": [["c", True, "x" * 513, "x"]]}
    assert list(validator.iter_errors({**record, "fidelity": long_value}))
