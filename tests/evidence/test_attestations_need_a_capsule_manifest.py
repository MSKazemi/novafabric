"""A run-capsule statement must bind a ``capsule.yaml`` (owner decision A40).

Producers refuse when the manifest is absent or empty. Verifiers fail a statement
whose capsule digest is that of empty input; such statements stay readable.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.completeness import (
    COMPLETENESS_PREDICATE_TYPE,
    CompletenessAssertion,
    attest_completeness,
    compute_completeness,
)
from novafabric.evidence.intoto import (
    CapsuleManifestMissingError,
    dsse_sign,
    dsse_verify,
    make_intoto_statement,
)
from novafabric.evidence.reperformance import (
    REPERFORMANCE_PREDICATE_TYPE,
    build_reperformance_attestation,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair, verify_with_pem
from novafabric.replay._result import ReplayResult
from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
EMPTY = hashlib.sha256(b"").hexdigest()
MESSAGE = "capsule.yaml missing: nothing to bind"
runner = CliRunner()


def _capsule(tmp_path: Path, manifest: str | None) -> Path:
    cap = tmp_path / RUN_ID
    cap.mkdir()
    if manifest is not None:
        (cap / "capsule.yaml").write_text(manifest)
    return cap


def _result() -> ReplayResult:
    return ReplayResult(
        replay_id="rp-1",
        replay_of_run_id=RUN_ID,
        mode="mocked",
        status="success",
        start_time="2026-10-22T00:00:00Z",
        end_time="2026-10-22T00:00:01Z",
        duration_ms=1000,
        policy_flags_used=[],
        env_warnings=[],
    )


def _keys(tmp_path: Path) -> tuple[LocalSigner, Path, Path]:
    priv, pub = generate_keypair(tmp_path / "keys")
    return LocalSigner(priv), priv, pub


def _signed(tmp_path: Path, signer: LocalSigner, predicate_type: str, digest: str) -> Path:
    statement = make_intoto_statement(
        predicate_type=predicate_type,
        subject_name=f"run-capsule/{RUN_ID}",
        subject_sha256=digest,
        predicate={"run_id": RUN_ID, "match": "exact", "replay_mode": "exact"},
    )
    path = tmp_path / "statement.intoto.json"
    path.write_text(json.dumps(dsse_sign(statement, signer)))
    return path


# ── producers ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("manifest", [None, ""], ids=["absent", "empty"])
def test_reperformance_refuses_without_a_manifest(
    tmp_path: Path, manifest: str | None
) -> None:
    with pytest.raises(CapsuleManifestMissingError, match=MESSAGE):
        build_reperformance_attestation(_capsule(tmp_path, manifest), _result())


@pytest.mark.parametrize("manifest", [None, ""], ids=["absent", "empty"])
def test_completeness_refuses_to_sign_without_a_manifest(
    tmp_path: Path, manifest: str | None
) -> None:
    cap = _capsule(tmp_path, manifest)
    signer, _, _ = _keys(tmp_path)
    assertion = compute_completeness(cap, run_id=RUN_ID)
    with pytest.raises(CapsuleManifestMissingError, match=MESSAGE):
        attest_completeness(cap, assertion, signer)


def test_cli_completeness_signs_nothing_for_an_empty_manifest(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "")
    _, priv, _ = _keys(tmp_path)
    out = tmp_path / "out.intoto.json"
    result = runner.invoke(
        app, ["evidence", "completeness", str(cap), "--key", str(priv), "-o", str(out)]
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert MESSAGE in " ".join(result.output.split())
    assert not out.exists()


def test_cli_attest_replay_reports_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(tmp_path, f"run_id: {RUN_ID}\ncommand: ['true']\n")
    _, priv, _ = _keys(tmp_path)
    out = tmp_path / "out.intoto.json"

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise CapsuleManifestMissingError

    monkeypatch.setattr("novafabric.cli.evidence.build_reperformance_attestation", refuse)
    result = runner.invoke(
        app,
        [
            "evidence", "attest-replay", str(cap), "--key", str(priv), "-o", str(out),
            "--output-dir", str(tmp_path / "replays"),
        ],
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert MESSAGE in " ".join(result.output.split())
    assert not out.exists()


# ── verifiers ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "predicate_type", [REPERFORMANCE_PREDICATE_TYPE, COMPLETENESS_PREDICATE_TYPE]
)
def test_verify_envelope_fails_an_empty_input_capsule_digest(
    tmp_path: Path, predicate_type: str
) -> None:
    signer, _, pub = _keys(tmp_path)
    path = _signed(tmp_path, signer, predicate_type, EMPTY)
    result = runner.invoke(app, ["verify-envelope", str(path), "--key", str(pub)])
    assert result.exit_code == 1, result.output
    said = " ".join(result.output.split())
    assert "FAILED" in said
    assert "empty input" in said


def test_verify_envelope_passes_a_real_capsule_digest(tmp_path: Path) -> None:
    signer, _, pub = _keys(tmp_path)
    path = _signed(tmp_path, signer, COMPLETENESS_PREDICATE_TYPE, "a" * 64)
    result = runner.invoke(app, ["verify-envelope", str(path), "--key", str(pub)])
    assert result.exit_code == 0, result.output


def test_an_existing_empty_input_statement_stays_readable(tmp_path: Path) -> None:
    signer, _, pub = _keys(tmp_path)
    path = _signed(tmp_path, signer, COMPLETENESS_PREDICATE_TYPE, EMPTY)
    pem = pub.read_bytes()
    statement = dsse_verify(
        json.loads(path.read_text()), lambda pae, sig: verify_with_pem(pem, pae, sig)
    )
    assert statement["subject"][0]["digest"]["sha256"] == EMPTY
    assertion = CompletenessAssertion.model_validate(
        {"run_id": RUN_ID, "generated_at": "2026-10-22T00:00:00Z"}
    )
    assert assertion.run_id == RUN_ID


def test_safety_case_does_not_count_an_empty_input_replay_attestation(
    tmp_path: Path,
) -> None:
    cap = _capsule(tmp_path, None)
    signer, _, pub = _keys(tmp_path)
    target = cap / "attestations" / "reperformance.json"
    target.parent.mkdir()
    source = _signed(tmp_path, signer, REPERFORMANCE_PREDICATE_TYPE, EMPTY)
    target.write_text(source.read_text())

    compiler = SafetyCaseCompiler(replay_public_keys=[pub.read_bytes()])
    case = compiler.build(cap, "clymer-generic-v0")

    claim = case.get_claim("C-record-integrity")
    assert claim is not None
    assert claim.backing_state is not BackingState.SUPPORTED
    assert claim.contest_reason is not None
    assert "empty input" in claim.contest_reason
