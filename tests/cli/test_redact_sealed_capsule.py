"""``nova redact`` and a sealed capsule.

The seal holds one SHA-256 per evidence file, so replacing ``redaction-proof.json``
(or any file the scan redacts) breaks it. By default the command refuses and changes
nothing. ``--force-unseal`` removes the seal first, keeps the old seal files under a
new name, records who, when and why, and ``nova verify`` then says the capsule is
unsealed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from assurance_challenge import corpus
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.server.capsule_delete import sealed_capsule

runner = CliRunner()

_SECRET = "AKIA" + "ABCDEFGHIJKLMNOP"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    result = runner.invoke(app, ["seal", "init", "--home", str(root)])
    assert result.exit_code == 0, result.output
    return root


@pytest.fixture
def cap(tmp_path: Path, home: Path) -> Path:
    """A really sealed capsule that holds a secret the rescan will redact."""
    capsule = tmp_path / "cap"
    files = corpus.files()
    files["outputs/stderr.txt"] = f"key {_SECRET}\n"
    corpus.seal(capsule, corpus.write(capsule, files, corpus.manifest()))
    assert _verify(capsule)[0] == 0
    return capsule


def _snapshot(capsule: Path) -> dict[str, bytes]:
    return {
        p.relative_to(capsule).as_posix(): p.read_bytes()
        for p in capsule.rglob("*")
        if p.is_file()
    }


def _verify(capsule: Path, *extra: str) -> tuple[int, str]:
    result = runner.invoke(app, ["verify", str(capsule), *extra])
    return result.exit_code, result.output


def _force(capsule: Path, *extra: str):  # type: ignore[no-untyped-def]
    return runner.invoke(
        app,
        ["redact", str(capsule), "--force-unseal", "--rationale", "leaked key", *extra],
    )


def _kept_dirs(capsule: Path) -> list[Path]:
    return sorted(capsule.glob(".seal.unsealed-*"))


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--strategy-override", "aws-access-key:hash"],
        ["--clear-unsafe-skips"],
        ["--mark-unsafe-skip", "f1", "--rationale", "r"],
    ],
    ids=["rescan", "override", "clear-skips", "mark-skip"],
)
def test_a_sealed_capsule_is_refused_and_nothing_is_written(cap: Path, args: list[str]) -> None:
    before = _snapshot(cap)
    result = runner.invoke(app, ["redact", str(cap), *args])
    assert result.exit_code == 2, result.output
    assert "sealed" in result.output
    assert "--force-unseal" in result.output
    assert _snapshot(cap) == before
    assert _verify(cap)[0] == 0


def test_force_unseal_needs_a_reason(cap: Path) -> None:
    before = _snapshot(cap)
    result = runner.invoke(app, ["redact", str(cap), "--force-unseal"])
    assert result.exit_code == 1, result.output
    assert "--rationale" in result.output
    assert _snapshot(cap) == before


@pytest.mark.parametrize(
    "args",
    [
        ["--strategy-override", "no-such-rule:mask"],
        ["--clear-unsafe-skips", "--mark-unsafe-skip", "nope"],
    ],
    ids=["unknown-rule", "unknown-finding"],
)
def test_a_command_that_fails_leaves_the_seal_in_place(cap: Path, args: list[str]) -> None:
    before = _snapshot(cap)
    result = _force(cap, *args)
    assert result.exit_code != 0, result.output
    assert _snapshot(cap) == before


def test_a_seal_that_already_fails_is_not_removed(cap: Path) -> None:
    """Unsealing would turn evidence of an edit into a plain "unsealed"."""
    (cap / "trace.jsonl").write_text('{"span_id": "edited"}\n')
    before = _snapshot(cap)
    result = _force(cap)
    assert result.exit_code == 2, result.output
    assert "already fails verification" in " ".join(result.output.split())
    assert _snapshot(cap) == before


def test_force_unseal_keeps_the_old_seal_and_records_why(cap: Path) -> None:
    old_seal = {p.name: p.read_bytes() for p in (cap / ".seal").iterdir()}
    result = _force(cap)
    assert result.exit_code == 0, result.output
    assert "UNSEALED" in result.output
    assert _SECRET not in (cap / "outputs" / "stderr.txt").read_text()
    assert not (cap / ".seal").exists()
    [kept] = _kept_dirs(cap)
    assert {
        p.name: p.read_bytes()
        for p in kept.iterdir()
        if p.name != "evidence_digests.removed.yaml"
    } == old_seal
    [event] = json.loads((cap / "unseal-record.json").read_text())["events"]
    assert event["reason"] == "leaked key"
    assert event["seal_moved_to"] == kept.name
    assert event["command"] == "nova redact"
    assert event["unsealed_by"]
    assert event["unsealed_at"].endswith("Z")
    assert event["seal_verified_before_removal"] is True
    # The digests described the sealed bytes; keeping them would read as an edit.
    assert "evidence_digests" not in yaml.safe_load((cap / "capsule.yaml").read_text())


def test_the_removed_digests_are_kept_byte_for_byte(cap: Path) -> None:
    before = (cap / "capsule.yaml").read_bytes()
    assert b"evidence_digests:" in before
    assert _force(cap).exit_code == 0
    [event] = json.loads((cap / "unseal-record.json").read_text())["events"]
    [kept] = _kept_dirs(cap)
    assert event["evidence_digests_kept_in"] == f"{kept.name}/evidence_digests.removed.yaml"
    removed = (cap / event["evidence_digests_kept_in"]).read_bytes()
    assert removed.startswith(b"evidence_digests:")
    after = (cap / "capsule.yaml").read_bytes()
    # What is kept is exactly what left the manifest; every other byte is unchanged.
    assert removed in before
    assert before.replace(removed, b"", 1) == after
    assert yaml.safe_load(removed)["evidence_digests"] == yaml.safe_load(before)[
        "evidence_digests"
    ]


def test_a_manifest_the_digests_cannot_be_cut_out_of_is_left_alone(
    tmp_path: Path, home: Path
) -> None:
    """Flow style (JSON in capsule.yaml): refuse rather than rewrite the manifest."""
    capsule = tmp_path / "flow"
    written = corpus.write(capsule, corpus.files(), corpus.manifest())
    (capsule / "capsule.yaml").write_text(json.dumps(written))
    corpus.seal(capsule, written)
    assert _verify(capsule)[0] == 0
    before = _snapshot(capsule)
    result = _force(capsule)
    assert result.exit_code == 2, result.output
    assert "evidence_digests" in result.output
    assert _snapshot(capsule) == before


def test_verify_says_unsealed_after_a_forced_redaction(cap: Path) -> None:
    assert _force(cap).exit_code == 0
    [event] = json.loads((cap / "unseal-record.json").read_text())["events"]
    code, output = _verify(cap)
    assert code == 1
    assert output == (
        "⊘ UNSEALED: the NovaSeal seal of cap was removed on purpose; this capsule is "
        "not verified.\n"
        f"  Unsealed by: {event['unsealed_by']}\n"
        f"  Unsealed at: {event['unsealed_at']}\n"
        "  Reason: leaked key\n"
        "  Seal before removal: verified\n"
        f"  Old seal kept at: {event['seal_moved_to']}/ (not checked)\n"
        f"  Removed evidence_digests kept in: {event['evidence_digests_kept_in']}\n"
        "  unseal-record.json is not signed: it says what was done and proves nothing.\n"
    )


def test_verify_json_says_unsealed(cap: Path) -> None:
    assert _force(cap).exit_code == 0
    code, output = _verify(cap, "--json")
    data = json.loads(output)
    assert code == 1
    assert (data["valid"], data["sealed"], data["unsealed"]) == (False, False, True)
    assert data["identity_trust"] == "none"
    assert data["not_covered_by_seal"] is None
    assert data["unseal"]["reason"] == "leaked key"
    assert "removed on purpose" in data["error"]


def test_a_secret_in_the_reason_is_not_stored(cap: Path) -> None:
    result = runner.invoke(
        app, ["redact", str(cap), "--force-unseal", "--rationale", f"found {_SECRET}"]
    )
    assert result.exit_code == 0, result.output
    assert _SECRET not in (cap / "unseal-record.json").read_text()


def test_a_second_rescan_leaves_the_old_seal_and_the_record(cap: Path) -> None:
    assert _force(cap).exit_code == 0
    [kept] = _kept_dirs(cap)
    record = (cap / "unseal-record.json").read_bytes()
    before = _snapshot(kept)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 0, result.output
    assert _snapshot(kept) == before
    assert (cap / "unseal-record.json").read_bytes() == record


def test_an_unsealed_capsule_keeps_its_delete_protection(cap: Path) -> None:
    assert _force(cap).exit_code == 0
    assert sealed_capsule(cap.parent, cap.name) is True


@pytest.mark.parametrize(
    "record",
    [
        "{not json",
        '{"events": []}',
        # A record may point only at a kept seal, never at evidence.
        '{"events": [{"unsealed_at": "t", "unsealed_by": "a", "reason": "r",'
        ' "command": "c", "seal_moved_to": "outputs",'
        ' "seal_verified_before_removal": true}]}',
    ],
    ids=["not-json", "no-events", "points-at-evidence"],
)
def test_verify_does_not_trust_an_unusable_record(tmp_path: Path, record: str) -> None:
    capsule = tmp_path / "plain"
    corpus.write(capsule, corpus.files(), corpus.manifest())
    (capsule / "unseal-record.json").write_text(record)
    code, output = _verify(capsule)
    assert code == 1
    assert "unseal-record.json cannot be used" in output
    assert "UNSEALED" not in output


def test_control_characters_in_a_record_do_not_reach_the_terminal(cap: Path) -> None:
    result = runner.invoke(
        app, ["redact", str(cap), "--force-unseal", "--rationale", "a\x1b[2J\nb"]
    )
    assert result.exit_code == 0, result.output
    code, output = _verify(cap)
    assert "\x1b" not in output
    assert "  Reason: a [2J b\n" in output


def test_an_unsealed_capsule_with_no_record_reads_as_before(tmp_path: Path) -> None:
    capsule = tmp_path / "plain"
    corpus.write(capsule, corpus.files(), corpus.manifest())
    code, output = _verify(capsule)
    assert code == 1
    assert "This capsule was not sealed with NovaSeal." in " ".join(output.split())
    assert runner.invoke(app, ["redact", str(capsule)]).exit_code == 0
    assert not (capsule / "unseal-record.json").exists()
