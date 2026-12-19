"""A signed evidence attestation is not issued over what the seal does not cover.

A file added after sealing, or a seal made before per-file digests, would be
vouched for by the attestation's signature: the command refuses and writes nothing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from novafabric.cli.main import app

from .test_uncovered_evidence import PROOF, _captured, _isolated, _key, _seal, runner

__all__ = ["_isolated"]

#: command -> arguments after the capsule; ``{key}`` / ``{out}`` / ``{replays}`` are filled in.
SIGNING = {
    "completeness": ["completeness", "--key", "{key}", "-o", "{out}"],
    "bind": ["bind", "--profile", "gdpr", "--key", "{key}", "-o", "{out}"],
    "bind-custody": ["bind-custody", "--key", "{key}", "-o", "{out}"],
    "bind-custody-unsigned": ["bind-custody", "-o", "{out}"],
    "attest-replay": [
        "attest-replay",
        "--key",
        "{key}",
        "--output-dir",
        "{replays}",
        "-o",
        "{out}",
    ],
}


def _run(command: str, capsule: Path, tmp_path: Path) -> tuple[int, str, Path]:
    out = tmp_path / "attestation.json"
    name, *rest = SIGNING[command]
    values = {"key": _key(tmp_path), "out": out, "replays": tmp_path / "replays"}
    result = runner.invoke(app, ["evidence", name, str(capsule), *[a.format(**values) for a in rest]])
    return result.exit_code, " ".join(result.output.split()), out


def _sealed_then(tmp_path: Path, how: str) -> Path:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path, with_digests=how != "pre-digest")
    if how == "added":
        (capsule / "planted.jsonl").write_text('{"planted": true}\n')
    if how == "changed":
        proof = capsule / PROOF
        proof.write_text(proof.read_text() + "\n")
    return capsule


@pytest.mark.parametrize("command", SIGNING)
def test_a_file_added_after_sealing_is_not_signed_over(command: str, tmp_path: Path) -> None:
    code, output, out = _run(command, _sealed_then(tmp_path, "added"), tmp_path)

    assert code == 1, output
    assert "files-not-covered" in output and "planted.jsonl" in output
    assert "Nothing written or signed" in output
    assert "--strict" not in output
    assert not out.exists()
    assert not (tmp_path / "replays").exists()


@pytest.mark.parametrize("command", SIGNING)
def test_a_seal_without_file_digests_is_not_signed_over(command: str, tmp_path: Path) -> None:
    code, output, out = _run(command, _sealed_then(tmp_path, "pre-digest"), tmp_path)

    assert code == 1, output
    assert "seal predates per-file digests" in output
    assert not out.exists()


@pytest.mark.parametrize("command", SIGNING)
def test_an_edited_sealed_file_is_still_refused_as_a_broken_seal(
    command: str, tmp_path: Path
) -> None:
    code, output, out = _run(command, _sealed_then(tmp_path, "changed"), tmp_path)

    assert code == 2, output
    assert not out.exists()


@pytest.mark.parametrize("how", ["covered", "unsealed"])
@pytest.mark.parametrize("command", SIGNING)
def test_a_fully_covered_or_never_sealed_capsule_is_still_attested(
    command: str, how: str, tmp_path: Path
) -> None:
    capsule = _captured(tmp_path) if how == "unsealed" else _sealed_then(tmp_path, how)

    code, output, out = _run(command, capsule, tmp_path)

    assert code == 0, output
    assert out.is_file()


@pytest.mark.parametrize(
    "argv", [["completeness"], ["bind", "--profile", "gdpr"]], ids=["completeness", "bind"]
)
def test_an_unsigned_assessment_still_reports(argv: list[str], tmp_path: Path) -> None:
    capsule = _sealed_then(tmp_path, "added")
    name, *rest = argv
    out = tmp_path / "report.json"

    result = runner.invoke(app, ["evidence", name, str(capsule), *rest, "-o", str(out)])

    assert result.exit_code == 0, result.output
    assert out.is_file()


def test_anchoring_adds_files_the_next_signed_attestation_refuses(tmp_path: Path) -> None:
    capsule = _sealed_then(tmp_path, "covered")
    key = _key(tmp_path)
    replay = runner.invoke(
        app,
        [
            "evidence", "attest-replay", str(capsule), "--key", str(key), "--anchor", "--certify",
            "--output-dir", str(tmp_path / "replays"), "-o", str(tmp_path / "replay.json"),
        ],
    )
    assert replay.exit_code == 0, replay.output

    code, output, out = _run("completeness", capsule, tmp_path)

    assert code == 1, output
    assert ".ledger/" in output
    assert not out.exists()
