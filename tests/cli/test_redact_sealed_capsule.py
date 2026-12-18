"""``nova redact`` and a sealed capsule.

The seal holds one SHA-256 per evidence file, so replacing ``redaction-proof.json``
(or any file the scan redacts) breaks it. By default the command refuses and changes
nothing. ``--force-unseal`` removes the seal first, keeps the old seal files under a
new name, records who, when and why, and ``nova verify`` then says the capsule is
unsealed.
"""

from __future__ import annotations

import errno
import importlib
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from assurance_challenge import corpus
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.capsule import _unseal
from novafabric.capsule._manifest_write import ManifestWriteError
from novafabric.capture.orchestrator import CaptureOrchestrator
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
        ["--strategy-override", "aws-access-key-id:hash"],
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


@pytest.mark.parametrize("step", ["keep-the-block", "rewrite-the-manifest"])
def test_a_failure_after_the_seal_is_gone_is_reported_as_unsealed(
    cap: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """"not unsealed" would be false once ``.seal/`` has been renamed."""
    real = _unseal.replace_capsule_file

    def fail_on_the_block(root: Path, rel: str, data: bytes, **kwargs: object) -> None:
        if rel.endswith("evidence_digests.removed.yaml"):
            raise OSError(28, "No space left on device")
        real(root, rel, data, **kwargs)  # type: ignore[arg-type]

    def fail_on_the_manifest(*_args: object, **_kwargs: object) -> None:
        raise ManifestWriteError("cannot write capsule.yaml: OSError")

    if step == "keep-the-block":
        monkeypatch.setattr(_unseal, "replace_capsule_file", fail_on_the_block)
    else:
        monkeypatch.setattr(_unseal, "write_capsule_manifest", fail_on_the_manifest)
    manifest = (cap / "capsule.yaml").read_bytes()

    result = _force(cap)

    flat = " ".join(result.output.split())
    assert result.exit_code == 2, result.output
    assert "UNSEALED, nothing redacted" in flat
    assert "not unsealed" not in flat
    assert not (cap / ".seal").exists()
    assert _SECRET in (cap / "outputs" / "stderr.txt").read_text()
    assert (cap / "capsule.yaml").read_bytes() == manifest
    [event] = json.loads((cap / "unseal-record.json").read_text())["events"]
    assert event["evidence_digests_kept_in"] is None  # they never left capsule.yaml
    assert "UNSEALED" in _verify(cap)[1]


def test_a_record_that_cannot_be_written_puts_the_seal_back(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(_unseal, "replace_capsule_file", fail)
    before = _snapshot(cap)
    result = _force(cap)
    assert result.exit_code == 2, result.output
    assert "not unsealed" in " ".join(result.output.split())
    assert _snapshot(cap) == before
    assert _verify(cap)[0] == 0


def test_a_rename_that_fails_leaves_no_record(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "Permission denied")

    before = _snapshot(cap)
    monkeypatch.setattr(_unseal.os, "rename", fail)
    result = _force(cap)
    assert result.exit_code == 2, result.output
    assert _snapshot(cap) == before


def test_a_second_command_does_not_unseal_at_the_same_time(cap: Path) -> None:
    fcntl = pytest.importorskip("fcntl")
    before = _snapshot(cap)
    fd = os.open(cap, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        result = _force(cap)
    finally:
        os.close(fd)
    assert result.exit_code == 2, result.output
    assert "another command" in " ".join(result.output.split())
    assert _snapshot(cap) == before


@pytest.mark.parametrize("record", ["deleted", "names-another-directory"])
def test_a_removed_seal_the_record_does_not_explain_is_reported(
    cap: Path, record: str
) -> None:
    """Deleting the record must not turn the capsule into a never-sealed one."""
    assert _force(cap).exit_code == 0
    [kept] = _kept_dirs(cap)
    path = cap / "unseal-record.json"
    if record == "deleted":
        path.unlink()
    else:
        other = ".seal.unsealed-20000101T000000Z"
        data = json.loads(path.read_text())
        data["events"][0]["seal_moved_to"] = other
        data["events"][0]["evidence_digests_kept_in"] = None
        path.write_text(json.dumps(data))

    code, output = _verify(cap)
    assert code == 1
    flat = " ".join(output.split())
    assert "UNSEALED (inconsistent)" in flat
    assert kept.name in flat
    assert "not sealed with NovaSeal" not in flat

    code, output = _verify(cap, "--json")
    data = json.loads(output)
    assert code == 1
    assert (data["valid"], data["sealed"], data["unsealed"]) == (False, False, True)
    assert data["inconsistent"] is True
    assert data["kept_seals"] == [kept.name]
    assert data["unseal"] is None


def test_the_record_says_where_the_digests_were(cap: Path, tmp_path: Path) -> None:
    """So the sealed capsule.yaml can be rebuilt and checked against the old seal."""
    sealed_manifest = (cap / "capsule.yaml").read_bytes()
    old_proof = (cap / "redaction-proof.json").read_bytes()
    assert _force(cap).exit_code == 0
    [event] = json.loads((cap / "unseal-record.json").read_text())["events"]
    removed = (cap / event["evidence_digests_kept_in"]).read_bytes()
    offset = event["evidence_digests_offset"]
    now = (cap / "capsule.yaml").read_bytes()
    assert now[:offset] + removed + now[offset:] == sealed_manifest

    # Put the old seal and the redacted files back on a copy: it verifies again.
    copy = tmp_path / "rebuilt"
    shutil.copytree(cap, copy)
    (copy / "capsule.yaml").write_bytes(sealed_manifest)
    (copy / "redaction-proof.json").write_bytes(old_proof)
    (copy / "outputs" / "stderr.txt").write_text(f"key {_SECRET}\n")
    (copy / event["evidence_digests_kept_in"]).unlink()
    (copy / event["seal_moved_to"]).rename(copy / ".seal")
    assert _verify(copy)[0] == 0


@pytest.mark.parametrize(
    "flags",
    [["--strategy-override", "aws-access-key-id:hash"], ["--review"]],
    ids=["override", "review"],
)
def test_a_skip_that_a_rescan_cannot_honour_is_refused_before_anything(
    cap: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    """A re-scan issues new finding_ids, so no id can match: do not unseal for it."""
    if flags == ["--review"]:
        tty = SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
        monkeypatch.setattr(importlib.import_module("novafabric.cli.redact"), "sys", tty)
    args = [*flags, "--mark-unsafe-skip", "f-known", "--rationale", "r"]
    for extra in (["--force-unseal"], []):  # sealed, then the same capsule unsealed
        if not extra:
            shutil.rmtree(cap / ".seal")
        before = _snapshot(cap)
        result = runner.invoke(app, ["redact", str(cap), *args, *extra])
        assert result.exit_code == 1, result.output
        assert "not present in re-scan proof" in " ".join(result.output.split())
        assert _snapshot(cap) == before


@pytest.fixture
def captured(tmp_path: Path, home: Path) -> Path:
    """A capsule written by the real capture path, then sealed: it validates."""
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    capsule = orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir
    assert (capsule / ".seal").is_dir()
    assert runner.invoke(app, ["validate", str(capsule)]).exit_code == 0
    return capsule


def test_an_unsealed_capsule_still_validates(captured: Path) -> None:
    assert _force(captured).exit_code == 0
    assert (captured / "unseal-record.json").is_file()
    assert _kept_dirs(captured)
    result = runner.invoke(app, ["validate", str(captured)])
    assert result.exit_code == 0, result.output


def test_an_evidence_bundle_carries_the_record_and_the_old_seal(
    captured: Path, tmp_path: Path
) -> None:
    assert _force(captured).exit_code == 0
    [kept] = _kept_dirs(captured)

    pem = tmp_path / "signing_key.pem"
    pem.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key = ["--key", str(pem)]

    refused = tmp_path / "refused.zip"
    result = runner.invoke(
        app, ["export-evidence", str(captured), *key, "-o", str(refused), "--require-seal"]
    )
    assert result.exit_code == 2, result.output
    assert not refused.exists()

    bundle = tmp_path / "bundle.zip"
    result = runner.invoke(app, ["export-evidence", str(captured), *key, "-o", str(bundle)])
    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(bundle) as archive:
        names = archive.namelist()
    assert any(n.endswith("/unseal-record.json") for n in names), names
    assert any(f"/{kept.name}/manifest.dsse" in n for n in names), names
    assert not any("/.seal/" in n for n in names), names
    result = runner.invoke(app, ["verify", str(bundle)])
    assert result.exit_code == 0, result.output


def _fail_after_the_rename(monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    """Make one step that follows the rename of ``.seal/`` fail."""
    real_write = _unseal._write_record
    real_replace = _unseal.replace_capsule_file
    records = []

    def on_record(*args: object) -> None:
        records.append(args)
        if len(records) == 2:
            raise OSError(28, "No space left on device")
        real_write(*args)  # type: ignore[arg-type]

    def on_block(root: Path, rel: str, data: bytes, **kwargs: object) -> None:
        if rel.endswith("evidence_digests.removed.yaml"):
            raise OSError(28, "No space left on device")
        real_replace(root, rel, data, **kwargs)  # type: ignore[arg-type]

    def on_manifest(*_args: object, **_kwargs: object) -> None:
        raise ManifestWriteError("cannot write capsule.yaml: OSError")

    if step == "keep-the-block":
        monkeypatch.setattr(_unseal, "replace_capsule_file", on_block)
    elif step == "rewrite-the-manifest":
        monkeypatch.setattr(_unseal, "write_capsule_manifest", on_manifest)
    else:
        monkeypatch.setattr(_unseal, "_write_record", on_record)


@pytest.mark.parametrize(
    "args", [[], ["--clear-unsafe-skips"]], ids=["rescan", "metadata-only"]
)
@pytest.mark.parametrize("step", ["keep-the-block", "rewrite-the-manifest", "record"])
def test_running_redact_again_finishes_a_partial_unseal(
    cap: Path, monkeypatch: pytest.MonkeyPatch, step: str, args: list[str]
) -> None:
    sealed_manifest = (cap / "capsule.yaml").read_bytes()
    with monkeypatch.context() as broken:
        _fail_after_the_rename(broken, step)
        first = _force(cap)
    assert first.exit_code == 2, first.output
    assert "Run `nova redact` again" in " ".join(first.output.split())

    result = runner.invoke(app, ["redact", str(cap), *args])

    assert result.exit_code == 0, result.output
    assert "evidence_digests" not in yaml.safe_load((cap / "capsule.yaml").read_text())
    [kept] = _kept_dirs(cap)
    [event] = json.loads((cap / "unseal-record.json").read_text())["events"]
    pointer = f"{kept.name}/evidence_digests.removed.yaml"
    assert event["evidence_digests_kept_in"] == pointer
    assert pointer in " ".join(result.output.split())
    removed = (cap / pointer).read_bytes()
    now = (cap / "capsule.yaml").read_bytes()
    assert sealed_manifest.replace(removed, b"", 1) == now
    offset = event["evidence_digests_offset"]
    if step == "record":  # the block had already left the manifest: offset unknown
        assert offset is None
    else:
        assert now[:offset] + removed + now[offset:] == sealed_manifest


def test_a_seal_that_cannot_be_put_back_names_the_directory_to_rename(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a record there is nothing for a second run to finish."""
    real_rename = os.rename
    renames = []

    def rename_once(src: object, dst: object) -> None:
        renames.append(src)
        if len(renames) > 1:
            raise PermissionError(13, "Permission denied")
        real_rename(src, dst)  # type: ignore[arg-type]

    def fail(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as broken:
        broken.setattr(_unseal.os, "rename", rename_once)
        broken.setattr(_unseal, "_write_record", fail)
        result = _force(cap)

    flat = " ".join(result.output.split())
    [kept] = _kept_dirs(cap)
    assert result.exit_code == 2, result.output
    assert f"Rename {kept.name}/ back to .seal/" in flat
    assert "Run `nova redact` again" not in flat
    (cap / kept.name).rename(cap / ".seal")
    assert _verify(cap)[0] == 0  # the advice restores the sealed capsule


def test_an_unsupported_lock_is_said_to_the_user(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_locks(*_args: object) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(
        _unseal, "fcntl", SimpleNamespace(flock=no_locks, LOCK_EX=2, LOCK_NB=4)
    )
    result = _force(cap)
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert "warning" in flat
    assert "could not lock the capsule directory" in flat


def test_the_lock_is_released_after_a_failure(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fcntl = pytest.importorskip("fcntl")

    def fail(*_args: object) -> None:
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as broken:
        broken.setattr(_unseal.os, "rename", fail)
        with pytest.raises(PermissionError):
            _unseal.unseal_capsule(cap, reason="r", command="nova redact")

    fd = os.open(cap, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if still held
    finally:
        os.close(fd)


@pytest.mark.parametrize("record", [True, False], ids=["unsealed", "never-sealed"])
def test_a_dangling_seal_link_is_a_failed_verification(
    cap: Path, record: bool
) -> None:
    """Something sits at ``.seal``: that is not "removed on purpose" or "never sealed"."""
    assert _force(cap).exit_code == 0
    if not record:
        (cap / "unseal-record.json").unlink()
        shutil.rmtree(_kept_dirs(cap)[0])
    (cap / ".seal").symlink_to("nowhere")

    code, output = _verify(cap)
    assert code == 1
    assert "UNSEALED" not in output
    assert "not sealed with NovaSeal" not in " ".join(output.split())

    code, output = _verify(cap, "--json")
    data = json.loads(output)
    assert code == 1
    assert data["valid"] is False
    assert not data.get("unsealed")
    assert data["sealed"] is not False
