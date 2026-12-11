"""``nova evidence bind`` on a capsule file it must refuse: exit 1, never a traceback.

``build_bindings`` raises ``CapsuleRequiredFileError`` (a ``CapsuleEntryError``)
for a link, FIFO or unreadable file where an evidence stream belongs. The command
caught only ``ValueError``/``FileNotFoundError``, so a symlinked
``model-calls.jsonl`` escaped as a traceback (CliRunner exit 1 with a
non-SystemExit exception). ``attest_bindings`` was called outside any handler.
"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.evidence import evidence_app
from novafabric.evidence.signing import generate_keypair

runner = CliRunner()
PROFILE = "nist-ai-rmf"


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: r1\n")
    return cap


def _flat(output: str) -> str:
    return " ".join(output.split())  # rich may wrap


def test_symlinked_evidence_stream_exits_1_with_a_named_refusal(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    outside = tmp_path / "secret.jsonl"
    outside.write_text(json.dumps({"gen_ai.request.model": "m"}) + "\n")
    (cap / "model-calls.jsonl").symlink_to(outside)
    out = tmp_path / "bindings.json"

    result = runner.invoke(evidence_app, ["bind", str(cap), "--profile", PROFILE, "-o", str(out)])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "Capsule file refused" in _flat(result.output)
    assert "Unknown audit profile" not in result.output
    assert not out.exists()


def test_symlinked_manifest_signs_nothing(tmp_path: Path) -> None:
    cap = tmp_path / "cap"
    cap.mkdir()
    real = tmp_path / "elsewhere.yaml"
    real.write_text("run_id: r1\n")
    (cap / "capsule.yaml").symlink_to(real)  # passes the resolver's exists()
    (cap / "model-calls.jsonl").write_text(json.dumps({"gen_ai.request.model": "m"}) + "\n")
    priv, _ = generate_keypair(tmp_path / "keys")
    out = tmp_path / "bindings.intoto.json"

    result = runner.invoke(
        evidence_app,
        ["bind", str(cap), "--profile", PROFILE, "--key", str(priv), "-o", str(out)],
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert not out.exists()


def test_unknown_profile_message_is_unchanged(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    result = runner.invoke(evidence_app, ["bind", str(cap), "--profile", "no-such-profile"])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "Unknown audit profile" in _flat(result.output)


def test_plain_capsule_still_binds(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "model-calls.jsonl").write_text(json.dumps({"gen_ai.request.model": "m"}) + "\n")
    out = tmp_path / "bindings.json"
    result = runner.invoke(evidence_app, ["bind", str(cap), "--profile", PROFILE, "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text())["bindings"]
