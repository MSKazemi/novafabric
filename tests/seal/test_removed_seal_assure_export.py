"""``nova assure``, the exports and the regression bridge treat a removed seal as ``nova verify`` does.

``verify`` reports TAMPERED when the NovaSeal log holds the run and no record explains the
missing ``.seal/``. Both of these read the same capsule as never sealed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule

from novafabric.assure.integrity import check_integrity
from novafabric.cli.main import app
from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    broken_seal,
    report_view,
    seal_for_log_claims,
    seal_is_valid_or_refuse,
)
from novafabric.eval.regression_bridge import ReviewedCase, promote_failure
from novafabric.evidence.signing import generate_keypair
from novafabric.interop.mlflow_link import MlflowLinkError, link_run
from novafabric.interop.otlp_export import OtlpExportError, export_capsule
from novafabric.replay._capsule_seal import read_capsule_seal

from .test_removed_seal_tampering import (  # noqa: F401 — home is a fixture
    OTHER,
    RUN,
    _capsule,
    _seal_into_log,
    home,
    runner,
)

KEPT_BY_HAND = ".seal.unsealed-x"


def test_assure_fails_integrity_on_a_removed_seal(home: Path) -> None:  # noqa: F811
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)

    result = check_integrity(capsule)

    assert result.state == "seal_invalid"
    assert "tampering" in " ".join(result.reasons)
    cli = runner.invoke(app, ["assure", str(capsule), "--format", "json"])
    assert cli.exit_code != 0, cli.output
    assert json.loads(cli.stdout)["integrity"] == "seal_invalid"


def test_an_export_refuses_a_removed_seal(home: Path) -> None:  # noqa: F811
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)

    for gate in (seal_is_valid_or_refuse, seal_for_log_claims):
        with pytest.raises(CapsuleSealInvalidError) as caught:
            gate(capsule)
        assert caught.value.reason == "seal_removed"
        assert "removed" in str(caught.value)


def test_a_report_says_a_removed_seal_is_invalid(home: Path) -> None:  # noqa: F811
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)

    assert broken_seal(capsule).status == "invalid"
    with report_view(capsule) as (_, seal):
        assert (seal.status, seal.reason) == ("invalid", "seal_removed")


def test_a_run_the_log_does_not_hold_stays_unsealed(home: Path) -> None:  # noqa: F811
    _seal_into_log(home, OTHER)
    capsule = _capsule(home, RUN)

    assert check_integrity(capsule).state == "unsealed"
    assert seal_is_valid_or_refuse(capsule) is False
    assert broken_seal(capsule).status is None


def _renamed_away(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A really sealed capsule whose ``.seal`` was renamed by hand, then edited."""
    seal_home(tmp_path / "home", monkeypatch)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)
    capsule = sealed_capsule(tmp_path / "run")
    (capsule / ".seal").rename(capsule / KEPT_BY_HAND)
    (capsule / "outputs" / "stdout.txt").write_text("edited\n")
    return capsule


@pytest.mark.parametrize("record", [None, "not json"], ids=["no-record", "unusable-record"])
def test_a_seal_renamed_away_without_a_record_is_refused_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str | None
) -> None:
    capsule = _renamed_away(tmp_path, monkeypatch)
    if record is not None:
        (capsule / "unseal-record.json").write_text(record)
    key, _pub = generate_keypair(tmp_path / "keys")
    out = tmp_path / "bundle.zip"

    done = runner.invoke(
        app, ["export-evidence", str(capsule), "--key", str(key), "--output", str(out)]
    )

    assert done.exit_code == 2, done.output
    assert not out.exists()
    with pytest.raises(CapsuleSealInvalidError) as caught:
        seal_is_valid_or_refuse(capsule)
    assert caught.value.reason == "seal_removed"
    assert broken_seal(capsule).status == "invalid"
    result = check_integrity(capsule)
    assert result.state == "seal_invalid"
    assert KEPT_BY_HAND in " ".join(result.reasons)


def test_otlp_and_mlflow_refuse_a_seal_renamed_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _renamed_away(tmp_path, monkeypatch)

    with pytest.raises(OtlpExportError, match="seal"):
        export_capsule(capsule, "http://127.0.0.1:9")
    with pytest.raises(MlflowLinkError, match="seal"):
        link_run(capsule, "a" * 32)


def test_replay_reads_a_seal_renamed_away_as_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _renamed_away(tmp_path, monkeypatch)

    seal = read_capsule_seal(capsule)

    assert (seal.state, seal.reason) == ("invalid", "seal_removed")


def _reviewed_case() -> ReviewedCase:
    return ReviewedCase(
        input="What is two plus two?",
        expected="4",
        reviewer="reviewer-1",
        data_license="CC0-1.0",
        rubric="exact match",
        group="incident-1",
        synthetic_or_redacted=True,
        pii_reviewed=True,
    )


def test_promotion_excludes_a_removed_seal(home: Path) -> None:  # noqa: F811
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)
    dataset = home / "regressions.jsonl"

    result = promote_failure(capsule, _reviewed_case(), dataset)

    assert (result.status, result.reasons) == ("excluded", ("seal_invalid",))
    assert not dataset.exists()


def test_promotion_excludes_a_seal_renamed_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _renamed_away(tmp_path, monkeypatch)
    dataset = tmp_path / "regressions.jsonl"

    result = promote_failure(capsule, _reviewed_case(), dataset)

    assert (result.status, result.reasons) == ("excluded", ("seal_invalid",))
    assert not dataset.exists()


def test_iso42001_refuses_a_removed_seal(home: Path) -> None:  # noqa: F811
    _seal_into_log(home, RUN)
    capsule = _capsule(home, RUN)
    catalog = home / "catalog.json"
    catalog.write_text('[{"control_id": "C-1", "evidence_kind": "eval_gate"}]')
    out = home / "report.json"

    done = runner.invoke(
        app,
        ["export-compliance", "iso42001", "--catalog", str(catalog), "--evidence", "eval_gate",
         "--capsule", str(capsule), "--out", str(out)],
    )

    assert done.exit_code == 2, done.output
    assert not out.exists()
    assert "removed" in done.output
