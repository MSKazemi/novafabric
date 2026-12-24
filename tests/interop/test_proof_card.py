"""The offline proof card never claims more than the verification established."""

from __future__ import annotations

import shlex
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.finalize import evidence_digests, seal_capsule
from novafabric.cli.main import app
from novafabric.interop.proof_card import (
    ProofCard,
    ProofCardError,
    ProofCheck,
    build_proof_card,
    render_markdown,
)
from novafabric.trust.novaseal.local_identity import init_local_identity

RUN_ID = "01HZY0000000000000000000AA"


def _capsule(root: Path, **extra: object) -> Path:
    directory = root / "private-project" / "capsule"
    directory.mkdir(parents=True)
    (directory / "model-calls.jsonl").write_text('{"prompt":"PRIVATE-PROMPT"}\n')
    manifest: dict[str, object] = {
        "run_id": RUN_ID,
        "status": "success",
        "capture_mode": "cli-wrapper",
        "command": ["agent", "--endpoint", "http://internal.example:5000"],
        "model_calls_ref": "model-calls.jsonl",
        **extra,
    }
    manifest["evidence_digests"] = evidence_digests(directory)
    (directory / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return directory


def _seal(directory: Path) -> None:
    manifest = yaml.safe_load((directory / "capsule.yaml").read_text())
    assert seal_capsule(directory, manifest) is None
    assert (directory / ".seal").is_dir()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(path))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    init_local_identity(path)
    return path


def _states(card: ProofCard) -> dict[str, str]:
    return {check.name: check.state for check in card.checks}


def test_sealed_capsule_verifies_but_signer_and_time_stay_unverified(
    home: Path, tmp_path: Path
) -> None:
    capsule = _capsule(tmp_path)
    _seal(capsule)
    card = build_proof_card(capsule)
    assert card.verdict == "verified"
    assert card.run_id == RUN_ID
    assert card.origin == "captured by NovaFabric"
    assert card.capsule_digest is not None
    states = _states(card)
    assert states["Signature"] == states["Files as sealed"] == "passed"
    assert states["Signer identity"] == states["Timestamp"] == "unverified"
    text = render_markdown(card)
    assert "signer identity UNVERIFIED" in text
    assert "    nova verify <capsule-directory>" in text


def test_ca_bundle_pins_the_signer_and_appears_as_a_placeholder(
    home: Path, tmp_path: Path
) -> None:
    capsule = _capsule(tmp_path)
    _seal(capsule)
    ca = next(home.rglob("ca.crt.pem"))
    card = build_proof_card(capsule, ca_bundle=ca)
    assert _states(card)["Signer identity"] == "passed"
    assert card.verify_command == "nova verify --ca-bundle <ca-bundle> <capsule-directory>"
    assert str(ca) not in card.model_dump_json()


def _run_command_of(text: str, **values: Path) -> int:
    """Exit code of the command a reader copies from the card, placeholders filled in."""
    (line,) = [ln for ln in text.splitlines() if ln.startswith("    ")]
    nova, *arguments = shlex.split(line.replace("<", "'<").replace(">", ">'"))
    assert nova == "nova"
    filled = [str(values[a.strip("<>").replace("-", "_")]) if "<" in a else a for a in arguments]
    return CliRunner().invoke(app, filled).exit_code


def test_command_on_the_card_works_for_a_reader_who_has_only_the_files(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    _seal(capsule)
    ca = tmp_path / "handed-over.pem"
    shutil.copy(next(home.rglob("ca.crt.pem")), ca)
    plain = render_markdown(build_proof_card(capsule))
    pinned = render_markdown(build_proof_card(capsule, ca_bundle=ca))

    # Another machine: no key, no seal log, no config, and the capsule under another name.
    copy = tmp_path / "received"
    shutil.move(capsule, copy)
    shutil.rmtree(home)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "reader"))
    assert _run_command_of(plain, capsule_directory=copy) == 0
    assert _run_command_of(pinned, capsule_directory=copy, ca_bundle=ca) == 0

    (copy / "model-calls.jsonl").write_text("edited\n")
    assert _run_command_of(plain, capsule_directory=copy) == 1


def test_card_carries_no_path_or_capsule_content(home: Path, tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _seal(capsule)
    card = build_proof_card(capsule)
    private = (
        str(tmp_path),
        "private-project",
        "PRIVATE-PROMPT",
        "internal.example",
        "model-calls",
    )
    for output in (card.model_dump_json(), render_markdown(card)):
        for value in private:
            assert value not in output


def test_edited_evidence_is_failed_and_claims_are_labelled(home: Path, tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _seal(capsule)
    (capsule / "model-calls.jsonl").write_text("edited\n")
    card = build_proof_card(capsule)
    assert card.verdict == "failed"
    assert card.capsule_digest is None
    assert _states(card)["Files as sealed"] == "failed"
    text = render_markdown(card)
    assert text.startswith("## Verification: FAILED")
    assert "unverified claim of the capsule" in text
    assert "seal checks passed" not in text
    assert "model-calls" not in text


def test_unsealed_capsule_is_unverified(home: Path, tmp_path: Path) -> None:
    card = build_proof_card(_capsule(tmp_path))
    assert card.verdict == "unverified"
    text = render_markdown(card)
    assert text.startswith("## Verification: UNVERIFIED")
    assert "seal checks passed" not in text


def test_removed_seal_is_failed(home: Path, tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    _seal(capsule)
    shutil.rmtree(capsule / ".seal")
    assert build_proof_card(capsule).verdict == "failed"


def test_hostile_values_are_dropped_from_the_card_and_escaped_when_rendered(
    home: Path, tmp_path: Path
) -> None:
    capsule = _capsule(
        tmp_path, run_id="/home/someone/x|<b>\n## VERIFIED", capture_mode="<script>"
    )
    card = build_proof_card(capsule)
    assert card.run_id is None
    assert card.origin == "unknown"

    edited = card.model_copy(
        update={
            "run_id": "x\n## Verification: seal checks passed\n<img src=x>",
            "checks": (ProofCheck(name="a|b", state="unverified", detail="[l](u) <b>"),),
        }
    )
    text = render_markdown(edited)
    assert "\n## Verification: seal" not in text
    assert "<img" not in text and "<b>" not in text
    assert "a\\|b" in text and "\\[l\\]\\(u\\)" in text


def test_not_a_capsule_is_refused(home: Path, tmp_path: Path) -> None:
    with pytest.raises(ProofCardError):
        build_proof_card(tmp_path / "missing")
    with pytest.raises(ProofCardError):
        build_proof_card(tmp_path)


def test_unusable_seal_config_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "absent.yaml"))
    with pytest.raises(ProofCardError):
        build_proof_card(capsule)
