"""A damaged ``capsule.yaml`` is a short error, and never a claim about a seal."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    seal_is_valid_or_refuse,
)
from novafabric.trust.novaseal import merkle


@pytest.mark.parametrize("mode", ["forensic", "mocked", "semantic", "exact"])
@pytest.mark.parametrize("manifest", ["a: [\n", "", "- a\n", "{}\n"])
def test_replay_refuses_a_damaged_manifest_without_a_traceback(
    tmp_path: Path, mode: str, manifest: str
) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(manifest)
    out = tmp_path / "out"

    result = CliRunner().invoke(
        app, ["replay", str(capsule), "--mode", mode, "--output-dir", str(out)]
    )

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "cannot replay" in result.stderr
    assert "capsule.yaml" in result.stderr
    assert not out.exists()


class _LogWithASeal:
    def run_index(self) -> merkle.RunIndex:
        return merkle.RunIndex({"a-run": [{"run_id": "a-run"}]})

    def close(self) -> None:
        pass


def test_damaged_manifest_is_refused_without_claiming_a_seal_was_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(merkle, "open_existing_merkle_log", lambda *a, **k: _LogWithASeal())
    (tmp_path / "capsule.yaml").write_text("a: [\n")

    with pytest.raises(CapsuleSealInvalidError) as excinfo:
        seal_is_valid_or_refuse(tmp_path)

    assert excinfo.value.reason == "seal_removed"
    assert "cannot be told whether" in str(excinfo.value)
    assert "was removed" not in str(excinfo.value)
