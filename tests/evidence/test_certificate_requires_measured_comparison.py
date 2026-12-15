"""A determinism certificate claims what was *measured*, never what was merely eligible.

``nova evidence attest-replay --mode exact`` re-executes nothing: it checks the
recorded run's preconditions. The ADR-0094 B certificate used to turn that
eligibility verdict into ``BIT_EXACT`` by feeding two invented sentinel digests
into the classifier, and the CLI signed it. These tests pin the corrected rule:

- ``BIT_EXACT`` needs a **measured digest pair** (the original run's outcome digest
  and the replay's, from an execution that actually ran), equal, with every
  required pin concrete;
- ``BOUNDED_EQUIVALENT`` needs a **measured metric** within its threshold;
- anything else is ``NON_DETERMINISTIC`` -- the downgrade the ADR already defines --
  and the signer refuses to sign a stronger claim than the evidence backs;
- certificates signed before this rule still parse, validate and verify.
"""

from __future__ import annotations

import base64
import json
import math
from pathlib import Path
from typing import Any

import pytest
import yaml
from _measured_pair import ORIGINAL_RUN_ID, capsule_hash, capsule_pair
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from novafabric.cli.evidence import evidence_app
from novafabric.evidence import replay_attestation as ra
from novafabric.evidence.intoto import dsse_verify
from novafabric.evidence.measured_outcome import measure_comparison
from novafabric.evidence.replay_attestation import (
    BoundedEquivalence,
    MeasuredComparison,
    PinnedBlock,
    PinnedEnv,
    PinnedModel,
    ReplayAttestation,
    UnsupportedEquivalenceError,
    attest_replay,
    classify_determinism,
    classify_match_verdict,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair, verify_with_pem
from novafabric.replay._result import ReplayResult

_REPO = Path(__file__).resolve().parents[2]
_SCHEMA = json.loads((_REPO / "schemas" / "replay-attestation.schema.json").read_text())
_LEGACY = _REPO / "tests" / "fixtures" / "replay-attestation"

_A = "ab" * 32
_B = "cd" * 32
_SENTINELS = {"outcome", "outcome:diverged"}

runner = CliRunner()


def _pinned(**model: Any) -> PinnedBlock:
    fields: dict[str, Any] = {
        "request_model": "llama-3.1-8b",
        "response_model": "llama-3.1-8b",
        "model_digest": "sha256:" + "2c" * 32,
        "seed": 42,
        "temperature": 0.0,
        "top_p": 1.0,
    }
    fields.update(model)
    return PinnedBlock(
        model=PinnedModel(**fields),
        env=PinnedEnv(
            lock_mode="deterministic",
            container_image_digest="sha256:" + "fc" * 32,
            python_lock_file_hash="sha256:" + "e3" * 32,
            inference_deterministic=True,
        ),
    )


def _measured(original: str = _A, replay: str = _A, **extra: Any) -> MeasuredComparison:
    return MeasuredComparison(
        original_outcome_digest=original,
        replay_outcome_digest=replay,
        executed=extra.pop("executed", True),
        **extra,
    )


def _cert(
    determinism_class: str = "BIT_EXACT",
    *,
    comparison: MeasuredComparison | None = None,
    pinned: PinnedBlock | None = None,
    **extra: Any,
) -> ReplayAttestation:
    fields: dict[str, Any] = {
        "run_id": "run-measured",
        "capsule_hash": "sha256:" + "9d" * 32,
        "replayed_at": "2026-12-15T08:00:00Z",
        "replay_mode": "exact",
        "outcome_digest": _A,
        "match": "exact" if determinism_class == "BIT_EXACT" else "not-compared",
        "determinism_class": determinism_class,
        "pinned": pinned or _pinned(),
        "comparison": comparison,
    }
    fields.update(extra)
    return ReplayAttestation(**fields)


@pytest.fixture()
def signer(tmp_path: Path) -> LocalSigner:
    priv, _ = generate_keypair(tmp_path / "keys")
    return LocalSigner(priv)


# --- eligibility is not execution evidence ------------------------------------------


def test_an_exact_verdict_alone_is_never_bit_exact() -> None:
    cls, reasons = classify_match_verdict("exact", _pinned())
    assert cls == "NON_DETERMINISTIC"
    assert any("measured comparison" in r for r in reasons), reasons


def test_the_exact_verdict_with_no_comparison_says_why_in_the_reasons() -> None:
    _, reasons = classify_match_verdict("exact", _pinned())
    joined = " ".join(reasons)
    assert "eligibility" in joined
    assert "nothing was re-executed" in joined


def test_no_sentinel_digest_ever_reaches_the_classifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []
    real = ra.classify_determinism

    def spy(original: str, replay: str, *args: Any, **kwargs: Any) -> Any:
        seen.append((original, replay))
        return real(original, replay, *args, **kwargs)

    monkeypatch.setattr(ra, "classify_determinism", spy)
    for verdict in ("exact", "semantic-match", "mismatch"):
        classify_match_verdict(verdict, _pinned())
    assert not [pair for pair in seen if set(pair) & _SENTINELS], seen


@pytest.mark.parametrize("verdict", ["exact", "semantic-match", "mismatch"])
def test_no_comparison_means_no_equivalence_class_for_any_verdict(verdict: str) -> None:
    cls, _ = classify_match_verdict(verdict, _pinned())
    assert cls == "NON_DETERMINISTIC"


def test_equal_blank_digests_are_not_a_measurement() -> None:
    assert classify_determinism("", "", _pinned()) == "NON_DETERMINISTIC"
    assert classify_determinism("  ", "  ", _pinned()) == "NON_DETERMINISTIC"


# --- a real measured comparison still earns the classes -----------------------------


def test_a_measured_equal_pair_under_full_pins_is_bit_exact() -> None:
    cls, reasons = classify_match_verdict("exact", _pinned(), _measured())
    assert cls == "BIT_EXACT"
    assert reasons == []


def test_measured_digests_that_differ_are_not_bit_exact() -> None:
    cls, reasons = classify_match_verdict("exact", _pinned(), _measured(_A, _B))
    assert cls == "NON_DETERMINISTIC"
    assert any("differ" in r for r in reasons), reasons


def test_a_measured_equal_pair_with_a_missing_pin_is_not_bit_exact() -> None:
    cls, reasons = classify_match_verdict("exact", _pinned(seed=None), _measured())
    assert cls == "NON_DETERMINISTIC"
    assert any("seed" in r for r in reasons), reasons


def test_a_failed_replay_is_not_bit_exact_even_with_equal_digests() -> None:
    cls, _ = classify_match_verdict("mismatch", _pinned(), _measured())
    assert cls == "NON_DETERMINISTIC"


@pytest.mark.parametrize(
    ("original", "replay", "executed"),
    [
        pytest.param(_A, _A, False, id="not-executed"),
        pytest.param("outcome", "outcome", True, id="sentinel"),
        pytest.param("outcome", "outcome:diverged", True, id="sentinel-pair"),
        pytest.param("", "", True, id="blank"),
        pytest.param("abc", "abc", True, id="not-a-sha256"),
    ],
)
def test_a_comparison_that_is_not_a_measurement_is_refused(
    original: str, replay: str, executed: bool
) -> None:
    with pytest.raises(UnsupportedEquivalenceError):
        classify_match_verdict(
            "exact", _pinned(), _measured(original, replay, executed=executed)
        )


def test_a_sha256_prefixed_digest_pair_is_the_same_measurement() -> None:
    cls, _ = classify_match_verdict(
        "exact", _pinned(), _measured("sha256:" + _A, _A)
    )
    assert cls == "BIT_EXACT"


# --- the signer refuses a claim the evidence does not back --------------------------


def test_the_signer_refuses_bit_exact_with_no_comparison(signer: LocalSigner) -> None:
    with pytest.raises(UnsupportedEquivalenceError, match="measured comparison"):
        attest_replay(_cert("BIT_EXACT"), signer)


def test_the_signer_refuses_bit_exact_when_the_pair_differs(signer: LocalSigner) -> None:
    with pytest.raises(UnsupportedEquivalenceError, match="differ"):
        attest_replay(_cert(comparison=_measured(_A, _B)), signer)


def test_the_signer_refuses_bit_exact_when_nothing_was_executed(signer: LocalSigner) -> None:
    with pytest.raises(UnsupportedEquivalenceError, match="executed"):
        attest_replay(_cert(comparison=_measured(executed=False)), signer)


def test_the_signer_refuses_bit_exact_over_an_underpinned_run(signer: LocalSigner) -> None:
    with pytest.raises(UnsupportedEquivalenceError, match="seed"):
        attest_replay(_cert(comparison=_measured(), pinned=_pinned(seed=None)), signer)


@pytest.mark.parametrize("mode", ["forensic", "mocked", "semantic", "intervention"])
def test_the_signer_refuses_bit_exact_from_a_mode_that_reproduces_nothing(
    signer: LocalSigner, mode: str
) -> None:
    with pytest.raises(UnsupportedEquivalenceError, match="replay_mode"):
        attest_replay(_cert(comparison=_measured(), replay_mode=mode), signer)


def test_the_signer_refuses_bit_exact_when_the_replay_failed(signer: LocalSigner) -> None:
    with pytest.raises(UnsupportedEquivalenceError, match="match"):
        attest_replay(_cert(comparison=_measured(), match="mismatch"), signer)


def _derived_cert(tmp_path: Path, **pair: Any) -> tuple[ReplayAttestation, Path, Path]:
    """A BIT_EXACT certificate whose comparison the capsules really produce."""
    original, replay = capsule_pair(tmp_path, **pair)
    comparison = measure_comparison(original, replay)
    cert = _cert(
        comparison=comparison,
        run_id=ORIGINAL_RUN_ID,
        capsule_hash=capsule_hash(original),
    )
    return cert, original, replay


def test_a_bit_exact_certificate_derived_from_the_capsules_signs_verifies_and_validates(
    tmp_path: Path, signer: LocalSigner
) -> None:
    cert, original, replay = _derived_cert(tmp_path)
    Draft202012Validator(_SCHEMA).validate(cert.to_record())
    envelope = attest_replay(cert, signer, original_capsule=original, replay_capsule=replay)
    statement = dsse_verify(envelope, lambda pae, sig: verify_with_pem(signer.public_pem, pae, sig))
    predicate = statement["predicate"]
    assert predicate["determinism_class"] == "BIT_EXACT"
    # the claim carries its basis, so a reader can see what was measured
    comparison = predicate["comparison"]
    assert comparison["executed"] is True
    assert comparison["original_outcome_digest"] == comparison["replay_outcome_digest"]
    assert "exact bytes" in comparison["method"]


# --- the comparison is derived from the capsules, never taken on trust ---------------


def _tamper(cert: ReplayAttestation, **fields: Any) -> ReplayAttestation:
    assert cert.comparison is not None
    return cert.model_copy(update={"comparison": cert.comparison.model_copy(update=fields)})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("replay_run_id", "01HXUNRELATEDREPLAY0000000", id="unrelated-replay-run"),
        pytest.param("original_run_id", "01HXUNRELATEDORIGINAL00000", id="unrelated-original-run"),
        pytest.param("replay_capsule_sha256", "0" * 64, id="swapped-replay-capsule"),
        pytest.param("original_capsule_sha256", "1" * 64, id="swapped-original-capsule"),
        pytest.param("scope", ["exit_code"], id="narrowed-scope"),
        pytest.param("method", "eyeballed", id="other-method"),
        pytest.param("replay_mode", "mocked", id="other-mode"),
        pytest.param("original_outcome_digest", "ef" * 32, id="altered-original-digest"),
        pytest.param("replay_outcome_digest", "ef" * 32, id="altered-replay-digest"),
    ],
)
def test_an_altered_or_unrelated_comparison_is_refused(
    tmp_path: Path, signer: LocalSigner, field: str, value: Any
) -> None:
    cert, original, replay = _derived_cert(tmp_path)
    with pytest.raises(UnsupportedEquivalenceError):
        attest_replay(
            _tamper(cert, **{field: value}), signer, original_capsule=original, replay_capsule=replay
        )


def test_a_fabricated_comparison_with_every_field_filled_in_is_refused(
    tmp_path: Path, signer: LocalSigner
) -> None:
    # identities, capsule digests, scope and method are all copied from the real pair, but
    # the digests are invented: still not what the capsules measure
    cert, original, replay = _derived_cert(tmp_path)
    forged = _tamper(cert, original_outcome_digest="ab" * 32, replay_outcome_digest="ab" * 32)
    with pytest.raises(UnsupportedEquivalenceError, match="not what the capsules measure"):
        attest_replay(forged, signer, original_capsule=original, replay_capsule=replay)


def test_a_comparison_without_identities_is_refused(tmp_path: Path, signer: LocalSigner) -> None:
    cert, original, replay = _derived_cert(tmp_path)
    bare = _tamper(
        cert,
        original_run_id=None,
        replay_run_id=None,
        original_capsule_sha256=None,
        replay_capsule_sha256=None,
        replay_mode=None,
        scope=None,
    )
    with pytest.raises(UnsupportedEquivalenceError):
        attest_replay(bare, signer, original_capsule=original, replay_capsule=replay)


def test_the_derived_comparison_names_both_executions_and_what_was_compared(
    tmp_path: Path,
) -> None:
    original, replay = capsule_pair(tmp_path)
    comparison = measure_comparison(original, replay)
    assert comparison.original_run_id == ORIGINAL_RUN_ID
    assert comparison.replay_run_id and comparison.replay_run_id != ORIGINAL_RUN_ID
    assert comparison.original_capsule_sha256 == capsule_hash(original).removeprefix("sha256:")
    assert comparison.replay_mode == "exact"
    assert comparison.scope == [
        "exit_code",
        "outputs/stdout.txt",
        "outputs/stderr.txt",
        "model-calls.jsonl",
        "tool-calls.jsonl",
        "file-effects.json",
    ]



def test_a_hand_built_comparison_is_not_evidence_without_the_capsules(
    signer: LocalSigner,
) -> None:
    # two equal sha256 strings and executed=True: a shape, not a measurement
    with pytest.raises(UnsupportedEquivalenceError, match="not evidence by itself"):
        attest_replay(_cert(comparison=_measured()), signer)


def test_a_hand_built_equal_pair_is_refused_when_the_replayed_output_differs(
    tmp_path: Path, signer: LocalSigner
) -> None:
    # The recorded run printed one answer, the replay another; the caller asserts equality.
    original, replay = capsule_pair(tmp_path, replay_stdout=b"answer: 41\n")
    cert = _cert(
        comparison=_measured(),
        run_id=ORIGINAL_RUN_ID,
        capsule_hash=capsule_hash(original),
    )
    with pytest.raises(UnsupportedEquivalenceError, match="not what the capsules measure"):
        attest_replay(cert, signer, original_capsule=original, replay_capsule=replay)


def test_the_measurement_itself_sees_different_output_and_exit_codes(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path / "a", replay_stdout=b"answer: 41\n")
    measured = measure_comparison(original, replay)
    assert measured.original_outcome_digest != measured.replay_outcome_digest
    original, replay = capsule_pair(tmp_path / "b", replay_exit=1)
    measured = measure_comparison(original, replay)
    assert measured.original_outcome_digest != measured.replay_outcome_digest
    original, replay = capsule_pair(tmp_path / "c", replay_stdout=None)  # stream vanished
    measured = measure_comparison(original, replay)
    assert measured.original_outcome_digest != measured.replay_outcome_digest


def test_a_replay_capsule_that_names_another_run_is_not_a_measurement(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path, replay_of="01HXSOMEOTHERRUN000000000")
    with pytest.raises(UnsupportedEquivalenceError, match="does not name this original"):
        measure_comparison(original, replay)


def test_a_capsule_with_no_exit_code_is_not_a_measurement(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    manifest = yaml.safe_load((original / "capsule.yaml").read_text())
    del manifest["exit_code"]
    (original / "capsule.yaml").write_text(yaml.dump(manifest))
    with pytest.raises(UnsupportedEquivalenceError, match="exit_code"):
        measure_comparison(original, replay)


def test_the_signer_refuses_capsules_that_are_not_the_certificates_subject(
    tmp_path: Path, signer: LocalSigner
) -> None:
    cert, original, replay = _derived_cert(tmp_path)
    other = _cert(
        comparison=cert.comparison, run_id="some-other-run", capsule_hash=capsule_hash(original)
    )
    with pytest.raises(UnsupportedEquivalenceError, match="not the run this certificate attests"):
        attest_replay(other, signer, original_capsule=original, replay_capsule=replay)
    stale = _cert(comparison=cert.comparison, run_id=ORIGINAL_RUN_ID, capsule_hash="sha256:" + "0" * 64)
    with pytest.raises(UnsupportedEquivalenceError, match="not the run this certificate attests"):
        attest_replay(stale, signer, original_capsule=original, replay_capsule=replay)


def test_the_signer_refuses_a_replay_capsule_from_another_mode(
    tmp_path: Path, signer: LocalSigner
) -> None:
    cert, original, replay = _derived_cert(tmp_path, replay_mode="mocked")
    with pytest.raises(UnsupportedEquivalenceError, match="ran in mode 'mocked'"):
        attest_replay(cert, signer, original_capsule=original, replay_capsule=replay)


@pytest.mark.parametrize(
    "bounded",
    [
        pytest.param(None, id="no-block"),
        pytest.param(BoundedEquivalence(metric="", distance=0.01, threshold=0.1), id="no-metric"),
        pytest.param(BoundedEquivalence(metric="cos", distance=0.5, threshold=0.1), id="outside"),
        pytest.param(
            BoundedEquivalence(metric="cos", distance=math.nan, threshold=0.1), id="nan-distance"
        ),
        pytest.param(
            BoundedEquivalence(metric="semantic-cosine", distance=0.04, threshold=0.1),
            id="typed-in-and-in-bound",
        ),
    ],
)
def test_the_signer_refuses_bounded_equivalence_it_cannot_re_derive(
    signer: LocalSigner, bounded: BoundedEquivalence | None
) -> None:
    # No replay mode measures a metric between an original run and its replay, so a
    # distance and threshold typed into the record are an assertion, never evidence.
    cert = _cert(
        "BOUNDED_EQUIVALENT",
        bounded_equivalence=bounded,
        replay_mode="semantic",
        match="semantic-match",
    )
    with pytest.raises(UnsupportedEquivalenceError, match="not evidence|no bounded_equivalence"):
        attest_replay(cert, signer)


def test_a_non_deterministic_certificate_always_signs(signer: LocalSigner) -> None:
    envelope = attest_replay(
        _cert("NON_DETERMINISTIC", pinned=_pinned(seed=None), reasons=["no measured comparison"]),
        signer,
    )
    statement = json.loads(base64.b64decode(envelope["payload"]))
    assert statement["predicate"]["determinism_class"] == "NON_DETERMINISTIC"


# --- the CLI: an exact-mode eligibility check keeps its attestation, loses the class ----


class _EligibleExactEngine:
    def __init__(self, *, capsule_dir: Path, flags: object, base_dir: Path) -> None:
        self._capsule_dir = capsule_dir
        self._mode = getattr(flags, "mode", "mocked")

    def run(self) -> ReplayResult:
        return ReplayResult(
            replay_id="rp-measured",
            replay_of_run_id=self._capsule_dir.name,
            mode=self._mode,
            status="success",
            start_time="2026-12-15T08:00:00Z",
            end_time="2026-12-15T08:00:05Z",
            duration_ms=5000,
            policy_flags_used=[],
            env_warnings=[],
            exact_eligible=True if self._mode == "exact" else None,
        )


def _fully_pinned_capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "run-measured"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run-measured\n")
    record = {
        "gen_ai.request.model": "llama-3.1-8b",
        "gen_ai.response.model": "llama-3.1-8b",
        "gen_ai.request.seed": 42,
        "gen_ai.request.temperature": 0.0,
        "gen_ai.request.top_p": 1.0,
        "model_digest": "sha256:" + "2c" * 32,
    }
    (capsule / "model-calls.jsonl").write_text(json.dumps(record) + "\n")
    (capsule / "env.lock").write_text(yaml.dump({"mode": "deterministic"}))
    return capsule


def _predicate(path: Path) -> dict[str, Any]:
    envelope = json.loads(path.read_text())
    statement = json.loads(base64.b64decode(envelope["payload"]).decode())
    predicate: dict[str, Any] = statement["predicate"]
    return predicate


def test_certify_on_an_eligible_exact_run_signs_no_equivalence_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.replay._engine.ReplayEngine", _EligibleExactEngine)
    capsule = _fully_pinned_capsule(tmp_path)
    priv, _ = generate_keypair(tmp_path / "keys")
    out = tmp_path / "reperformance.intoto.json"
    res = runner.invoke(
        evidence_app,
        ["attest-replay", str(capsule), "--key", str(priv), "-o", str(out),
         "--mode", "exact", "--certify"],
    )
    assert res.exit_code == 0, res.output
    # the eligibility attestation is preserved exactly as before ...
    base = _predicate(out)
    assert base["match"] == "not-compared"  # exact mode checks eligibility; it compares nothing
    assert base["replay_mode"] == "exact"
    # ... but the certificate claims no reproducibility it did not measure
    cert = _predicate(tmp_path / "replay-attestation-run-measured.intoto.json")
    assert cert["determinism_class"] == "NON_DETERMINISTIC"
    assert "comparison" not in cert
    assert any("measured comparison" in r for r in cert["reasons"]), cert["reasons"]
    assert "BIT_EXACT" not in res.output
    Draft202012Validator(_SCHEMA).validate(cert)


# --- certificates signed before this rule keep working -------------------------------


def test_a_certificate_signed_before_the_rule_still_verifies_and_parses() -> None:
    envelope = json.loads((_LEGACY / "legacy-bit-exact-eligibility-only.intoto.json").read_text())
    public_pem = (_LEGACY / "legacy-signer-public.pem").read_bytes()
    statement = dsse_verify(envelope, lambda pae, sig: verify_with_pem(public_pem, pae, sig))
    predicate = statement["predicate"]
    assert predicate["determinism_class"] == "BIT_EXACT"
    assert "comparison" not in predicate  # the legacy record carries no basis
    Draft202012Validator(_SCHEMA).validate(predicate)
    parsed = ReplayAttestation(**predicate)
    assert parsed.determinism_class == "BIT_EXACT"
    assert parsed.comparison is None
    assert parsed.to_record() == predicate  # round-trips byte-for-byte as JSON data
