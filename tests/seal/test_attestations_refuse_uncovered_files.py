"""A signed evidence attestation is not issued over what the seal does not cover.

A file added after sealing, or a seal made before per-file digests, would be
vouched for by the attestation's signature: the command refuses and writes nothing.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.cli.main import app
from novafabric.evidence.admissibility import reverify_admissibility
from novafabric.evidence.merkle import capsule_merkle_root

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


# ── the files ``--anchor`` itself writes ─────────────────────────────────────

MARK = "planted-marker"
ANCHOR_NAMES = ("attestations.jsonl", ".ledger/checkpoint.json", ".ledger/trace.chain.json")


def _anchor_replay(capsule: Path, tmp_path: Path, *extra: str) -> Any:
    return runner.invoke(
        app,
        [
            "evidence", "attest-replay", str(capsule), "--key", str(_key(tmp_path)), *extra,
            "--output-dir", str(tmp_path / "replays"), "-o", str(tmp_path / "replay.json"),
        ],
    )


def _plant_anchor_names(capsule: Path) -> None:
    (capsule / ".ledger").mkdir()
    for name in ANCHOR_NAMES:
        record = {"checkpoint_id": MARK, "capsule_id": MARK, "timestamp": "1999-01-01T00:00:00Z"}
        (capsule / name).write_text(json.dumps(record) + "\n")


def _statement(envelope: Path) -> str:
    return base64.b64decode(json.loads(envelope.read_text())["payload"]).decode()


@pytest.mark.parametrize("command", SIGNING)
def test_an_anchored_sealed_capsule_is_still_attested(command: str, tmp_path: Path) -> None:
    capsule = _sealed_then(tmp_path, "covered")
    first = _anchor_replay(capsule, tmp_path, "--anchor", "--certify")
    assert first.exit_code == 0, first.output
    assert (capsule / ".ledger" / "checkpoint.json").is_file()

    code, output, out = _run(command, capsule, tmp_path)

    assert code == 0, output
    assert out.is_file()


@pytest.mark.parametrize(
    "name", [".ledger/notes.json", ".ledger/absent-stream.chain.json", "ledger.jsonl"]
)
def test_a_foreign_file_beside_the_anchor_is_refused(name: str, tmp_path: Path) -> None:
    capsule = _sealed_then(tmp_path, "covered")
    assert _anchor_replay(capsule, tmp_path, "--anchor").exit_code == 0
    (capsule / name).write_text("{}\n")

    code, output, out = _run("completeness", capsule, tmp_path)

    assert code == 1, output
    assert f"(1): {name}" in output
    assert not out.exists()


def test_a_planted_file_with_an_anchor_name_is_evidence_nowhere(tmp_path: Path) -> None:
    capsule = _sealed_then(tmp_path, "covered")
    root_before = capsule_merkle_root(capsule)
    _plant_anchor_names(capsule)

    for command in ("completeness", "bind", "bind-custody"):
        code, output, out = _run(command, capsule, tmp_path)
        assert code == 0, output
        if command == "bind-custody":
            block = json.loads(out.read_text())
            acquisition = block["chain_of_custody"]["acquisition"]
            assert acquisition["hash_at_acquisition"] == root_before
            witnessed = reverify_admissibility(
                block,
                capsule_dir=capsule,
                trusted_public_pem=None,
                audit_log_path=tmp_path / "audit.jsonl",
                timestamp_ok=False,
            )
            assert witnessed.points["hash"], witnessed.reasons
        else:
            signed = _statement(out)
            assert MARK not in signed
            assert "attestations.jsonl" not in signed and ".ledger" not in signed
        out.unlink()

    result = _anchor_replay(capsule, tmp_path, "--certify")

    assert result.exit_code == 0, result.output
    certificate = next(tmp_path.glob("replay-attestation-*.intoto.json"))
    assert MARK not in _statement(certificate)
    assert MARK not in _statement(tmp_path / "replay.json")


def test_a_ledger_sealed_with_the_capsule_is_still_referenced(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    assert _anchor_replay(capsule, tmp_path, "--anchor").exit_code == 0
    _seal(capsule, tmp_path)
    checkpoint = json.loads((capsule / ".ledger" / "checkpoint.json").read_text())

    result = _anchor_replay(capsule, tmp_path, "--certify")

    assert result.exit_code == 0, result.output
    certificate = next(tmp_path.glob("replay-attestation-*.intoto.json"))
    assert checkpoint["checkpoint_id"] in _statement(certificate)
