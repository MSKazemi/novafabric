"""``nova consent attest`` signs a capsule Merkle root: only over what the seal covers."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from novafabric.cli.main import app

from .test_uncovered_evidence import PROOF, _captured, _isolated, _key, _seal, runner

__all__ = ["_isolated"]


def _consented(tmp_path: Path, how: str) -> Path:
    capsule = _captured(tmp_path)
    recorded = runner.invoke(
        app,
        [
            "consent", "record", "--capsule", str(capsule), "--subject",
            "human:fp:9f2c4a1b7e0d5638", "--purpose", "dpv:ServiceProvision",
            "--scope", "dpv:Store",
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    if how != "unsealed":
        _seal(capsule, tmp_path, with_digests=how != "pre-digest")
    if how == "added":
        (capsule / "planted.jsonl").write_text('{"planted": true}\n')
    if how == "edited":
        proof = capsule / PROOF
        proof.write_text(proof.read_text() + "\n")
    return capsule


def _attest(capsule: Path, tmp_path: Path) -> tuple[int, str, Path]:
    out = tmp_path / "consent.intoto.json"
    result = runner.invoke(
        app,
        ["consent", "attest", "--capsule", str(capsule), "--key", str(_key(tmp_path)),
         "-o", str(out)],
    )
    return result.exit_code, " ".join(result.output.split()), out


@pytest.mark.parametrize(
    ("how", "exit_code", "said"),
    [
        ("edited", 2, "failed seal verification"),
        ("added", 1, "planted.jsonl"),
        ("pre-digest", 1, "seal predates per-file digests"),
    ],
)
def test_consent_is_not_signed_over_what_the_seal_does_not_cover(
    how: str, exit_code: int, said: str, tmp_path: Path
) -> None:
    code, output, out = _attest(_consented(tmp_path, how), tmp_path)

    assert code == exit_code, output
    assert said in output
    assert not out.exists()


@pytest.mark.parametrize("how", ["covered", "unsealed"])
def test_a_covered_or_never_sealed_capsule_still_attests_consent(
    how: str, tmp_path: Path
) -> None:
    code, output, out = _attest(_consented(tmp_path, how), tmp_path)

    assert code == 0, output
    assert out.is_file()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs POSIX permissions that apply to the current user",
)
@pytest.mark.parametrize("sealed", [True, False])
def test_consent_is_not_signed_over_a_file_that_cannot_be_read(
    tmp_path: Path, sealed: bool
) -> None:
    capsule = _consented(tmp_path, "covered" if sealed else "unsealed")
    unreadable = capsule / PROOF
    mode = unreadable.stat().st_mode
    unreadable.chmod(0)
    try:
        code, output, out = _attest(capsule, tmp_path)
    finally:
        unreadable.chmod(mode)
    assert code != 0, output
    assert not out.exists()
    assert "Traceback" not in output
