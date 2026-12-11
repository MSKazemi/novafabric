"""``nova consent attest`` builds its default file name from the capsule's ``run_id``."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.hitl.consent import build_consent_receipt, record_consent

runner = CliRunner()


def _capsule(tmp_path: Path, run_id: str) -> Path:
    receipt = build_consent_receipt(
        consent_id="consent-0001",
        subject_ref="human:fp:9f2c4a1b7e0d5638",
        purpose="dpv:ServiceProvision",
        action=["dpv:Store"],
        given_at="2026-01-01T00:00:00Z",
    )
    outcome = record_consent({"run_id": run_id}, receipt)
    assert outcome.recorded
    capsule = tmp_path / "cap"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(outcome.capsule, sort_keys=False))
    return capsule


def _attest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_id: str, *extra: str
) -> tuple[int, Path]:
    capsule = _capsule(tmp_path, run_id)
    private_key, _ = generate_keypair(tmp_path / "keys")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    result = runner.invoke(
        app,
        ["consent", "attest", "--capsule", str(capsule), "--key", str(private_key), *extra],
    )
    return result.exit_code, cwd


def test_a_plain_run_id_names_the_default_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, cwd = _attest(tmp_path, monkeypatch, "run-1")

    assert code == 0
    assert (cwd / "run-1.consent.intoto.json").is_file()


def test_a_run_id_with_a_parent_reference_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, cwd = _attest(tmp_path, monkeypatch, "../escaped")

    assert code == 1
    assert not (cwd.parent / "escaped.consent.intoto.json").exists()


def test_an_explicit_output_still_works_for_such_a_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, cwd = _attest(tmp_path, monkeypatch, "../escaped", "--output", "att.json")

    assert code == 0
    assert (cwd / "att.json").is_file()
