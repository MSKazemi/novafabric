"""ADR-0336 D3: a sealed capsule whose evidence digests do not match cannot pass.

The signature is verified too: ``test_assure_verifies_the_seal.py``.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from assurance_challenge import corpus
from typer.testing import CliRunner

from novafabric.cli.main import app


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    result = CliRunner().invoke(app, ["seal", "init", "--home", str(root)])
    assert result.exit_code == 0, result.output
    return root


@pytest.fixture
def sealed(tmp_path: Path, home: Path) -> Path:
    cap = tmp_path / "cap"
    corpus.seal(cap, corpus.write(cap, corpus.files(), corpus.manifest()))
    return cap


def _assure(cap: Path, expected_exit: int) -> dict[str, Any]:
    result = CliRunner().invoke(app, ["assure", str(cap), "--format", "json"])
    assert result.exit_code == expected_exit, result.output
    data = json.loads(result.stdout)
    assert isinstance(data, dict)
    return data


def test_an_intact_sealed_capsule_matches(sealed: Path) -> None:
    data = _assure(sealed, 0)
    assert data["integrity"] == "digests_match"
    assert data["overall_status"] == "PASS"


def test_an_unsealed_capsule_is_reported_and_not_failed(tmp_path: Path) -> None:
    cap = tmp_path / "plain"
    corpus.write(cap, corpus.files(), corpus.manifest())
    (cap / "trace.jsonl").write_text(corpus.jsonl({"span_id": "other"}))
    data = _assure(cap, 0)
    assert data["integrity"] == "unsealed"


def _edit(cap: Path) -> None:
    (cap / "trace.jsonl").write_text(corpus.jsonl({"span_id": "s1", "status": "error"}))


def _delete(cap: Path) -> None:
    (cap / "outputs" / "stdout.txt").unlink()


def _edit_manifest(cap: Path) -> None:
    written = yaml.safe_load((cap / "capsule.yaml").read_text())
    written["duration_ms"] = 11
    (cap / "capsule.yaml").write_text(yaml.safe_dump(written))


@pytest.mark.parametrize(
    ("damage", "named"),
    [
        (_edit, "trace.jsonl"),
        (_delete, "outputs/stdout.txt"),
        (_edit_manifest, "duration_ms"),
    ],
    ids=["edited", "deleted", "manifest"],
)
def test_changed_evidence_fails_and_is_named(sealed: Path, damage: Any, named: str) -> None:
    damage(sealed)
    data = _assure(sealed, 1)
    assert data["integrity"] == "digest_mismatch"
    assert data["overall_status"] == "FAIL"
    assert named in " ".join(data["integrity_detail"])
    assert data["fail_count"] == 0  # no category is blamed for it


def test_a_link_where_a_sealed_file_was_is_a_mismatch(sealed: Path) -> None:
    """``outputs/stdout.txt`` is read by no check, so only the digests can refuse it."""
    target = sealed.parent / "outside.txt"
    (sealed / "outputs" / "stdout.txt").rename(target)
    os.symlink(target, sealed / "outputs" / "stdout.txt")
    data = _assure(sealed, 1)
    assert data["integrity"] == "digest_mismatch"
    assert "outputs/stdout.txt" in " ".join(data["integrity_detail"])


def test_a_proof_added_after_sealing_is_refused_when_the_manifest_names_it(
    tmp_path: Path, home: Path
) -> None:
    """A captured capsule names its files with ``*_ref``, so a later one is caught."""
    content = corpus.files()
    proof = content.pop("redaction-proof.json")
    cap = tmp_path / "noproof"
    fields = corpus.manifest(redaction_proof_ref="redaction-proof.json")
    corpus.seal(cap, corpus.write(cap, content, fields))
    (cap / "redaction-proof.json").write_text(proof)
    data = _assure(cap, 1)
    assert data["integrity"] == "digest_mismatch"
    assert "redaction-proof.json" in " ".join(data["integrity_detail"])


def test_a_file_derived_after_sealing_does_not_fail(sealed: Path) -> None:
    (sealed / "c2pa-manifest.json").write_text("{}")
    assert _assure(sealed, 0)["integrity"] == "digests_match"


def _garbage(cap: Path) -> None:
    (cap / ".seal" / "manifest.dsse").write_text("not an envelope")


def _empty(cap: Path) -> None:
    (cap / ".seal" / "manifest.dsse").write_text("")


def _no_envelope(cap: Path) -> None:
    (cap / ".seal" / "manifest.dsse").unlink()


def _seal_is_a_file(cap: Path) -> None:
    shutil.rmtree(cap / ".seal")
    (cap / ".seal").write_text("")


def _seal_is_a_link(cap: Path) -> None:
    (cap / ".seal").rename(cap.parent / "elsewhere")
    os.symlink(cap.parent / "elsewhere", cap / ".seal")


@pytest.mark.parametrize(
    "damage", [_garbage, _empty, _no_envelope, _seal_is_a_file, _seal_is_a_link]
)
def test_an_unreadable_seal_is_never_read_as_unsealed(sealed: Path, damage: Any) -> None:
    damage(sealed)
    data = _assure(sealed, 1)
    assert data["integrity"] == "unverifiable"
    assert data["overall_status"] == "FAIL"


def _rewrite_payload(cap: Path, change: Any) -> None:
    """Change the signed payload without re-signing: the signature is now wrong."""
    path = cap / ".seal" / "manifest.dsse"
    envelope = json.loads(path.read_text())
    payload = json.loads(base64.b64decode(envelope["payload"]))
    change(payload)
    envelope["payload"] = base64.b64encode(json.dumps(payload).encode()).decode()
    path.write_text(json.dumps(envelope))


def _rewrite_digests(cap: Path, table: dict[str, Any]) -> None:
    """Give the envelope and ``capsule.yaml`` the same new digest table."""
    _rewrite_payload(cap, lambda payload: payload.update(evidence_digests=table))
    written = yaml.safe_load((cap / "capsule.yaml").read_text())
    written["evidence_digests"] = table
    (cap / "capsule.yaml").write_text(yaml.safe_dump(written))


def test_digests_rewritten_without_signing_fail(sealed: Path) -> None:
    """A rewritten envelope matches the edited files; its signature does not verify."""
    _edit(sealed)
    _rewrite_digests(sealed, corpus.digests(sealed))
    assert _assure(sealed, 1)["integrity"] == "seal_invalid"
    assert CliRunner().invoke(app, ["verify", str(sealed)]).exit_code == 1


def _sealed_without_digests(tmp_path: Path) -> Path:
    cap = tmp_path / "old"
    written = corpus.write(cap, corpus.files(), corpus.manifest())
    del written["evidence_digests"]
    (cap / "capsule.yaml").write_text(yaml.safe_dump(written))
    corpus.seal(cap, written)
    return cap


def test_a_seal_without_digests_covers_no_file_and_fails(tmp_path: Path, home: Path) -> None:
    """Nothing says whether the files were edited, so the checks cannot vouch for them."""
    data = _assure(_sealed_without_digests(tmp_path), 1)
    assert data["integrity"] == "unbound_evidence"
    assert data["overall_status"] == "FAIL"
    assert "without evidence digests" in " ".join(data["integrity_detail"])
    assert data["fail_count"] == 0


def test_a_broken_seal_without_digests_is_reported_as_broken(
    tmp_path: Path, home: Path
) -> None:
    cap = _sealed_without_digests(tmp_path)
    _rewrite_payload(cap, lambda payload: payload.update(duration_ms=11))
    written = yaml.safe_load((cap / "capsule.yaml").read_text())
    written["duration_ms"] = 11
    (cap / "capsule.yaml").write_text(yaml.safe_dump(written))
    assert _assure(cap, 1)["integrity"] == "seal_invalid"


@pytest.mark.parametrize("damage", [None, _edit, _garbage], ids=["intact", "edited", "garbage"])
def test_the_text_report_states_integrity(
    sealed: Path, damage: Any
) -> None:
    if damage is not None:
        damage(sealed)
    result = CliRunner().invoke(app, ["assure", str(sealed)])
    line = next(x for x in result.output.splitlines() if x.startswith("Integrity:"))
    assert ("FAIL" in line) is (damage is not None)
    assert "nova assure pins no signer" in result.output


def test_a_hostile_file_name_is_shown_inert(sealed: Path) -> None:
    hostile = {"[red]x\n\x1b[2J": {"sha256": "sha256:0"}}
    _rewrite_digests(sealed, {**corpus.digests(sealed), **hostile})
    result = CliRunner().invoke(app, ["assure", str(sealed)])
    assert result.exit_code == 1
    assert "\x1b[2J" not in result.output
    assert "[red]x" in result.output
