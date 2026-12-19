"""``nova ledger anchor`` signs only what a seal covers and lines the key signed.

The checkpoint it signs chains every ``.jsonl`` stream. ``attestations.jsonl`` is
written after sealing by design, so each of its lines carries its own signature.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence.signing import LocalSigner
from novafabric.trust.ledger import _anchor as anchor_module

from .test_uncovered_evidence import PROOF, _captured, _isolated, _key, _seal, runner

__all__ = ["_isolated"]

STREAM = "attestations.jsonl"


def _sealed_then(tmp_path: Path, how: str) -> Path:
    capsule = _captured(tmp_path)
    if how == "unsealed":
        return capsule
    _seal(capsule, tmp_path, with_digests=how != "pre-digest")
    if how == "added":
        (capsule / "planted.jsonl").write_text('{"planted": true}\n')
    if how == "edited":
        proof = capsule / PROOF
        proof.write_text(proof.read_text() + "\n")
    return capsule


def _anchor(capsule: Path, key: Path) -> tuple[int, str]:
    result = runner.invoke(app, ["ledger", "anchor", str(capsule), "--key", str(key)])
    return result.exit_code, " ".join(result.output.split())


def _replay_anchor(capsule: Path, key: Path, tmp_path: Path) -> tuple[int, str, Path]:
    out = tmp_path / "replay.json"
    result = runner.invoke(
        app,
        [
            "evidence", "attest-replay", str(capsule), "--key", str(key), "--anchor",
            "--output-dir", str(tmp_path / "replays"), "-o", str(out),
        ],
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
def test_anchor_does_not_sign_over_what_the_seal_does_not_cover(
    how: str, exit_code: int, said: str, tmp_path: Path
) -> None:
    capsule = _sealed_then(tmp_path, how)

    code, output = _anchor(capsule, _key(tmp_path))

    assert code == exit_code, output
    assert said in output
    assert not (capsule / ".ledger").exists()


@pytest.mark.parametrize("how", ["covered", "unsealed"])
def test_lines_signed_by_the_key_are_chained_again(how: str, tmp_path: Path) -> None:
    capsule = _sealed_then(tmp_path, how)
    key = _key(tmp_path)

    for _ in range(2):
        code, output, _out = _replay_anchor(capsule, key, tmp_path)
        assert code == 0, output
    code, output = _anchor(capsule, key)

    assert code == 0, output
    lines = [json.loads(line) for line in (capsule / STREAM).read_text().splitlines()]
    assert len(lines) == 2
    assert all(line["signature"]["sig"] for line in lines)


def _signed_line(tmp_path: Path, key: Path, how: str = "unsealed") -> tuple[Path, dict[str, Any]]:
    capsule = _sealed_then(tmp_path, how)
    code, output, _out = _replay_anchor(capsule, key, tmp_path)
    assert code == 0, output
    return capsule, json.loads((capsule / STREAM).read_text())


def _planted(tmp_path: Path, key: Path, what: str) -> Path:
    """A capsule whose ``attestations.jsonl`` holds a line *key* did not sign for it."""
    if what == "unsigned":
        capsule = _sealed_then(tmp_path, "covered")
        (capsule / STREAM).write_text('{"attestation_sha256": "planted"}\n')
    elif what == "not-json":
        capsule = _sealed_then(tmp_path, "covered")
        (capsule / STREAM).write_text("planted\n")
    elif what == "other-key":
        other = tmp_path / "other"
        other.mkdir()
        capsule, _line = _signed_line(tmp_path, _key(other))
    elif what == "edited":
        capsule, line = _signed_line(tmp_path, key)
        line["attestation_file"] = "planted.json"
        (capsule / STREAM).write_text(json.dumps(line) + "\n")
    else:  # copied from another capsule
        donor_dir = tmp_path / "donor"
        donor_dir.mkdir()
        _donor, line = _signed_line(donor_dir, key)
        capsule = _sealed_then(tmp_path, "unsealed")
        (capsule / STREAM).write_text(json.dumps(line) + "\n")
    return capsule


PLANTED = ("unsigned", "not-json", "other-key", "edited", "copied")


@pytest.mark.parametrize("what", PLANTED)
def test_anchor_refuses_a_line_the_key_did_not_sign(what: str, tmp_path: Path) -> None:
    key = _key(tmp_path)
    capsule = _planted(tmp_path, key, what)
    checkpoint = capsule / ".ledger" / "checkpoint.json"
    before = checkpoint.read_bytes() if checkpoint.exists() else None

    code, output = _anchor(capsule, key)

    assert code == 1, output
    assert "attestations.jsonl line 1" in output
    assert (checkpoint.read_bytes() if checkpoint.exists() else None) == before


def test_attest_replay_anchor_signs_nothing_over_a_planted_line(tmp_path: Path) -> None:
    capsule = _planted(tmp_path, _key(tmp_path), "unsigned")
    before = (capsule / STREAM).read_bytes()

    code, output, out = _replay_anchor(capsule, _key(tmp_path), tmp_path)

    assert code == 1, output
    assert "attestations.jsonl line 1" in output
    assert not out.exists()
    assert not (tmp_path / "replays").exists()
    assert (capsule / STREAM).read_bytes() == before


@pytest.mark.parametrize("what", ["unsigned", "other-key"])
def test_the_refusal_says_why_and_what_to_do(
    what: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(tmp_path)
    if what == "unsigned":  # as a version before lines were signed left it
        signed_with = key
        capsule = _sealed_then(tmp_path, "covered")
        (capsule / STREAM).write_text('{"attestation_sha256": "old"}\n')
        with monkeypatch.context() as patched:
            patched.setattr(anchor_module, "verify_attestation_lines", lambda *_: None)
            assert _anchor(capsule, key)[0] == 0
        said = ["carries no signature", "written before lines were signed cannot be re-anchored"]
    else:
        other = tmp_path / "other"
        other.mkdir()
        signed_with = _key(other)
        capsule, _line = _signed_line(tmp_path, signed_with)
        said = [
            "is not signed by this key",
            f"keyid {LocalSigner(signed_with).keyid}",
            "Anchor with the key that signed the lines",
        ]

    code, output = _anchor(capsule, key)

    assert code == 1, output
    for phrase in [*said, "existing checkpoint still verifies"]:
        assert phrase in output
    public = tmp_path / "signer.pub.pem"
    public.write_bytes(LocalSigner(signed_with).public_pem)
    verified = runner.invoke(app, ["ledger", "verify", str(capsule), "--pubkey", str(public)])
    assert verified.exit_code == 0, verified.output


def _anchored_then_sealed(tmp_path: Path, key: Path) -> Path:
    """A capsule anchored first and sealed after, so the seal covers the anchor's files."""
    capsule = _captured(tmp_path)
    code, output, _out = _replay_anchor(capsule, key, tmp_path)
    assert code == 0, output
    _seal(capsule, tmp_path)
    return capsule


def _files(capsule: Path) -> dict[str, bytes]:
    return {
        p.relative_to(capsule).as_posix(): p.read_bytes()
        for p in sorted(capsule.rglob("*"))
        if p.is_file()
    }


@pytest.mark.parametrize("command", ["ledger-anchor", "attest-replay"])
def test_anchoring_never_rewrites_a_file_the_seal_covers(command: str, tmp_path: Path) -> None:
    key = _key(tmp_path)
    capsule = _anchored_then_sealed(tmp_path, key)
    before = _files(capsule)
    (tmp_path / "replay.json").unlink()

    if command == "ledger-anchor":
        code, output = _anchor(capsule, key)
    else:
        code, output, out = _replay_anchor(capsule, key, tmp_path)
        assert not out.exists()

    assert code == 1, output
    assert "the seal covers" in output and ".ledger/checkpoint.json" in output
    assert "still verifies" in output
    assert "cannot be anchored again" in output and "before sealing" not in output
    assert _files(capsule) == before
    assert runner.invoke(app, ["verify", str(capsule)]).exit_code == 0


def test_a_seal_covering_only_the_stream_still_refuses_an_appending_anchor(
    tmp_path: Path,
) -> None:
    key = _key(tmp_path)
    capsule = _captured(tmp_path)
    code, output, _out = _replay_anchor(capsule, key, tmp_path)
    assert code == 0, output
    shutil.rmtree(capsule / ".ledger")
    _seal(capsule, tmp_path)
    before = _files(capsule)

    code, output, _out = _replay_anchor(capsule, key, tmp_path)

    assert code == 1, output
    assert "attestations.jsonl" in output
    assert "`nova ledger anchor`, which appends no line" in output
    assert _files(capsule) == before
    # ledger anchor appends nothing, so it may still write the ledger beside the seal
    code, output = _anchor(capsule, key)
    assert code == 0, output
    assert runner.invoke(app, ["verify", str(capsule)]).exit_code == 0


# ── what can be done with a sealed capsule, through the product's own commands ────


def test_a_capsule_sealed_at_capture_is_anchored_after_and_stays_sealed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seal(_captured(tmp_path), tmp_path)  # writes the key and novaseal.yaml
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "novaseal.yaml"))
    (tmp_path / "sealed").mkdir()
    capsule = CaptureOrchestrator(base_dir=tmp_path / "sealed").run(
        command=[sys.executable, "-c", "print('hi')"]
    ).capsule_dir
    assert (capsule / ".seal" / "manifest.dsse").is_file(), "capture did not seal"
    key = _key(tmp_path)

    for _ in range(2):
        code, output = _anchor(capsule, key)
        assert code == 0, output

    assert runner.invoke(app, ["verify", str(capsule)]).exit_code == 0


def test_no_command_seals_a_capsule_after_it_was_anchored(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    assert _anchor(capsule, _key(tmp_path))[0] == 0

    result = runner.invoke(app, ["seal", "sign", str(capsule / "capsule.yaml")])

    assert result.exit_code == 2, result.output
    assert not (capsule / ".seal").exists()
