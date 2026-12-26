"""``nova redact`` stops at its time limit and has then changed nothing.

The scan's writes are held until every file has been read. The clock is faked, so where
the limit is reached does not depend on how fast the machine is.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from assurance_challenge import corpus
from typer.testing import CliRunner

from novafabric.audit import AuditLog
from novafabric.capsule import _unseal
from novafabric.capsule._manifest_write import ManifestWriteError
from novafabric.capture import _redaction_limit, secrets
from novafabric.capture._redaction_limit import (
    DEFAULT_TIME_LIMIT_SECONDS,
    ENV_TIME_LIMIT,
    MAX_TIME_LIMIT_SECONDS,
    RedactionTimeLimitError,
    StagedRedaction,
    resolve_time_limit,
    time_limit,
)
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.masking._pipeline import default_targets

runner = CliRunner()

_SECRET = "AKIA" + "ABCDEFGHIJKLMNOP"


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "log" / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    return path


@pytest.fixture
def cap(tmp_path: Path, log: Path) -> Path:
    """A rewrite (two of them), a binary to drop and a secret-named file to drop."""
    capsule = tmp_path / "caps" / "run-1"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: run-1\n")
    (capsule / "trace.jsonl").write_text(json.dumps({"k": _SECRET}) + "\n")
    (capsule / "outputs" / "a.txt").write_text(f"key {_SECRET}\n")
    (capsule / "outputs" / "b.bin").write_bytes(b"\x00\x01 " + _SECRET.encode() + b" \x00")
    (capsule / "outputs" / f"{_SECRET}.txt").write_text("named after a key\n")
    (capsule / "outputs" / "z.txt").write_text("nothing here\n")
    return capsule


def _snapshot(capsule: Path) -> dict[str, bytes]:
    return {
        p.relative_to(capsule).as_posix(): p.read_bytes()
        for p in capsule.rglob("*")
        if p.is_file()
    }


def _expire_after(monkeypatch: pytest.MonkeyPatch, writes: int) -> list[str]:
    """The limit is reached once *writes* files have a write or removal held for them."""
    held: list[str] = []
    replace, remove = StagedRedaction.replace, StagedRedaction.remove

    def _replace(self: StagedRedaction, ref: str, data, *, file_mode: int) -> None:  # type: ignore[no-untyped-def]
        replace(self, ref, data, file_mode=file_mode)
        held.append(ref)

    def _remove(self: StagedRedaction, ref: str) -> None:
        remove(self, ref)
        held.append(ref)

    monkeypatch.setattr(StagedRedaction, "replace", _replace)
    monkeypatch.setattr(StagedRedaction, "remove", _remove)
    monkeypatch.setattr(
        _redaction_limit, "_clock", lambda: 1e9 if len(held) >= writes else 0.0
    )
    return held


def test_a_normal_run_is_redacted_as_before(cap: Path) -> None:
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 0, result.output
    after = _snapshot(cap)
    assert not any(_SECRET.encode() in data for data in after.values())
    assert "outputs/b.bin" not in after
    assert f"outputs/{_SECRET}.txt" not in after
    assert json.loads(after["redaction-proof.json"])["findings_count"]["total"] == 4


@pytest.mark.parametrize("writes", [1, 2, 3, 4])
def test_the_limit_leaves_the_capsule_as_it_was(
    cap: Path, log: Path, monkeypatch: pytest.MonkeyPatch, writes: int
) -> None:
    before = _snapshot(cap)
    held = _expire_after(monkeypatch, writes)
    result = runner.invoke(app, ["redact", str(cap), "--time-limit", "7"])
    assert result.exit_code == 2, result.output
    assert len(held) == writes, "the limit was not reached part way through the scan"
    assert "time limit of 7 s reached" in result.output
    assert ENV_TIME_LIMIT in result.output
    assert _snapshot(cap) == before  # no rewrite, no removal, no proof, no temporary file
    [entry] = [json.loads(line) for line in log.read_text().splitlines()]
    assert entry["details"]["completed"] is False
    assert "time limit of 7 s" in entry["details"]["refused"]
    assert _SECRET not in log.read_text()
    assert AuditLog(log).verify() == []


def test_an_earlier_proof_is_kept_when_the_limit_is_reached(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof = json.dumps({"findings": [], "unsafe_skips": [], "proof_id": "earlier"})
    (cap / "redaction-proof.json").write_text(proof)
    _expire_after(monkeypatch, 1)
    assert runner.invoke(app, ["redact", str(cap)]).exit_code == 2
    assert (cap / "redaction-proof.json").read_text() == proof


def test_a_failure_during_the_scan_changes_nothing(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _snapshot(cap)

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("read error")

    monkeypatch.setattr(secrets.SecretScannerV0, "_drop_named", _fail)
    assert runner.invoke(app, ["redact", str(cap)]).exit_code != 0
    assert _snapshot(cap) == before


def test_a_file_written_during_the_scan_is_not_overwritten(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = secrets.SecretScannerV0.scan_and_redact

    def _scan_then_append(self: secrets.SecretScannerV0) -> dict[str, object]:
        proof = real(self)
        with (cap / "trace.jsonl").open("a") as fh:
            fh.write('{"late": 1}\n')
        return proof

    monkeypatch.setattr(secrets.SecretScannerV0, "scan_and_redact", _scan_then_append)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 2, result.output
    assert "changed while it was scanned" in result.output
    assert (cap / "trace.jsonl").read_text().endswith('{"late": 1}\n')
    assert (cap / "outputs" / "b.bin").exists()
    assert not (cap / "redaction-proof.json").exists()


def test_a_hold_placed_during_the_scan_stops_the_writes(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.retention.holds import place_hold

    real = secrets.SecretScannerV0.scan_and_redact

    def _scan_then_hold(self: secrets.SecretScannerV0) -> dict[str, object]:
        proof = real(self)
        place_hold("other", "case 1", actor="t")
        return proof

    before = _snapshot(cap)
    monkeypatch.setattr(secrets.SecretScannerV0, "scan_and_redact", _scan_then_hold)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 2, result.output
    assert "legal hold" in result.output
    assert _snapshot(cap) == before


def test_large_files_and_writes_held_on_disk(
    cap: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setattr(_redaction_limit.tempfile, "tempdir", str(spool))
    monkeypatch.setattr(_redaction_limit, "_HELD_IN_MEMORY_BYTES", 8)
    monkeypatch.setattr(secrets, "MAX_ARTIFACT_SCAN_BYTES", 4)  # every artifact is streamed
    os.chmod(cap / "outputs" / "a.txt", 0o600)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 0, result.output
    assert not any(_SECRET.encode() in data for data in _snapshot(cap).values())
    assert (cap / "outputs" / "a.txt").stat().st_mode & 0o777 == 0o600
    assert list(spool.iterdir()) == []


def test_the_limit_with_writes_held_on_disk_leaves_no_temporary_file(
    cap: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setattr(_redaction_limit.tempfile, "tempdir", str(spool))
    monkeypatch.setattr(_redaction_limit, "_HELD_IN_MEMORY_BYTES", 8)
    before = _snapshot(cap)
    _expire_after(monkeypatch, 2)
    assert runner.invoke(app, ["redact", str(cap)]).exit_code == 2
    assert _snapshot(cap) == before
    assert list(spool.iterdir()) == []


# -- a sealed capsule ----------------------------------------------------------


@pytest.fixture
def sealed(tmp_path: Path, log: Path) -> Path:
    result = runner.invoke(app, ["seal", "init", "--home", str(tmp_path / "nf")])
    assert result.exit_code == 0, result.output
    capsule = tmp_path / "sealed"
    files = corpus.files()
    files["outputs/stderr.txt"] = f"key {_SECRET}\n"
    manifest = {**corpus.manifest(), "note": f"key {_SECRET}"}
    corpus.seal(capsule, corpus.write(capsule, files, manifest))
    return capsule


def _force(capsule: Path, *extra: str):  # type: ignore[no-untyped-def]
    return runner.invoke(
        app,
        ["redact", str(capsule), "--force-unseal", "--rationale", "leaked key", *extra],
    )


def test_the_limit_leaves_a_sealed_capsule_sealed(
    sealed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _snapshot(sealed)
    _expire_after(monkeypatch, 1)
    result = _force(sealed)
    assert result.exit_code == 2, result.output
    assert "time limit" in result.output
    assert _snapshot(sealed) == before
    assert runner.invoke(app, ["verify", str(sealed)]).exit_code == 0


def test_force_unseal_redacts_the_manifest_after_unsealing(sealed: Path) -> None:
    result = _force(sealed)
    assert result.exit_code == 0, result.output
    assert _SECRET not in (sealed / "capsule.yaml").read_text()
    assert _SECRET not in (sealed / "outputs" / "stderr.txt").read_text()
    assert "evidence_digests" not in (sealed / "capsule.yaml").read_text()
    proof = json.loads((sealed / "redaction-proof.json").read_text())
    refs = [t["ref"] for t in proof["targets"]]
    assert refs.count("capsule.yaml") == 1
    assert {f["target_ref"] for f in proof["findings"]} >= {"capsule.yaml", "outputs/stderr.txt"}
    assert proof["findings_count"]["total"] == len(proof["findings"])


# -- the setting ---------------------------------------------------------------


def test_the_limit_comes_from_the_option_then_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert resolve_time_limit() == DEFAULT_TIME_LIMIT_SECONDS
    monkeypatch.setenv(ENV_TIME_LIMIT, "30")
    assert resolve_time_limit() == 30
    assert resolve_time_limit(5) == 5


@pytest.mark.parametrize("bad", ["0", "-1", "1.5", "ten", str(MAX_TIME_LIMIT_SECONDS + 1)])
def test_an_unusable_limit_is_refused_before_anything_is_read(
    cap: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    before = _snapshot(cap)
    monkeypatch.setenv(ENV_TIME_LIMIT, bad)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 2, result.output
    assert ENV_TIME_LIMIT in result.output
    assert _snapshot(cap) == before


@pytest.mark.parametrize("bad", ["0", str(MAX_TIME_LIMIT_SECONDS + 1)])
def test_an_option_outside_the_bounds_is_a_usage_error(cap: Path, bad: str) -> None:
    before = _snapshot(cap)
    assert runner.invoke(app, ["redact", str(cap), "--time-limit", bad]).exit_code == 2
    assert _snapshot(cap) == before


def test_a_scan_outside_a_time_limit_is_never_stopped(
    cap: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan at the end of a capture: a limit there would leave a run unredacted."""
    monkeypatch.setenv(ENV_TIME_LIMIT, "1")
    monkeypatch.setattr(_redaction_limit, "_clock", lambda: 1e9)
    secrets.SecretScannerV0(cap, "run-1").scan_and_redact()
    assert _SECRET not in (cap / "trace.jsonl").read_text()


def test_the_limit_ends_with_its_block(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr(_redaction_limit, "_clock", lambda: now[0])
    with time_limit(1):
        _redaction_limit.checkpoint()
        now[0] = 1.0
        with pytest.raises(RedactionTimeLimitError):
            _redaction_limit.checkpoint()
    _redaction_limit.checkpoint()


# -- anything added during the scan --------------------------------------------


def _during_the_artifacts(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    """Run *change* once, while ``outputs/`` is scanned (the record streams are done)."""
    real = secrets.SecretScannerV0._scan_artifact
    done: list[bool] = []

    def _scan(self: secrets.SecretScannerV0, path: Path, ref: str, kind: str):  # type: ignore[no-untyped-def]
        if not done:
            done.append(True)
            change()
        return real(self, path, ref, kind)

    monkeypatch.setattr(secrets.SecretScannerV0, "_scan_artifact", _scan)


def _append(path: Path) -> None:
    with path.open("a") as fh:
        fh.write(json.dumps({"k": _SECRET}) + "\n")


@pytest.mark.parametrize(
    "rel",
    ["model-calls.jsonl", "tool-calls.jsonl", "outputs/late.txt", "lineage.jsonl"],
    ids=["clean-stream-appended", "new-stream", "new-output", "new-fixed-file"],
)
def test_what_is_added_during_the_scan_stops_the_redaction(
    cap: Path, monkeypatch: pytest.MonkeyPatch, rel: str
) -> None:
    (cap / "model-calls.jsonl").write_text('{"clean": 1}\n')
    before = _snapshot(cap)
    _during_the_artifacts(monkeypatch, lambda: _append(cap / rel))
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 2, result.output
    assert "changed while it was scanned" in result.output
    after = _snapshot(cap)
    assert "redaction-proof.json" not in after
    assert {k: v for k, v in after.items() if k != rel} == {
        k: v for k, v in before.items() if k != rel
    }


# -- writes that do not finish -------------------------------------------------


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), KeyboardInterrupt()])
def test_writes_that_stop_part_way_are_said_to_be_partial(
    cap: Path, log: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    real = _redaction_limit.replace_capsule_file
    written: list[str] = []

    def _second_fails(root: Path, ref: str, data, **kwargs):  # type: ignore[no-untyped-def]
        if written:
            raise error
        written.append(ref)
        real(root, ref, data, **kwargs)

    monkeypatch.setattr(_redaction_limit, "replace_capsule_file", _second_fails)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code != 0
    said = " ".join(result.output.split())
    assert "may be partly redacted" in said
    assert "no new redaction proof" in said
    assert "nothing was redacted" not in said
    assert len(written) == 1
    assert not (cap / "redaction-proof.json").exists()
    [entry] = [json.loads(line) for line in log.read_text().splitlines()]
    assert entry["details"]["completed"] is False


# -- nothing is written before the scan has ended ------------------------------


def _interrupt_the_unseal(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave *capsule* unsealed with ``evidence_digests`` still in ``capsule.yaml``."""

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise ManifestWriteError("cannot write capsule.yaml: OSError")

    with monkeypatch.context() as patch:
        patch.setattr(_unseal, "write_capsule_manifest", _fail)
        assert _force(capsule).exit_code == 2
    assert "evidence_digests" in (capsule / "capsule.yaml").read_text()


def test_the_limit_does_not_finish_an_interrupted_unseal(
    sealed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _interrupt_the_unseal(sealed, monkeypatch)
    before = _snapshot(sealed)
    _expire_after(monkeypatch, 1)
    result = runner.invoke(app, ["redact", str(sealed)])
    assert result.exit_code == 2, result.output
    assert "time limit" in result.output
    assert _snapshot(sealed) == before


def test_the_next_run_finishes_an_interrupted_unseal_and_redacts(
    sealed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _interrupt_the_unseal(sealed, monkeypatch)
    result = runner.invoke(app, ["redact", str(sealed)])
    assert result.exit_code == 0, result.output
    manifest = (sealed / "capsule.yaml").read_text()
    assert "evidence_digests" not in manifest
    assert _SECRET not in manifest


@pytest.mark.parametrize("unfinished", [False, True], ids=["sealed", "unfinished-unseal"])
def test_a_manifest_that_cannot_be_scanned_is_not_unsealed_first(
    sealed: Path, monkeypatch: pytest.MonkeyPatch, unfinished: bool
) -> None:
    if unfinished:
        _interrupt_the_unseal(sealed, monkeypatch)
    before = _snapshot(sealed)
    real = secrets.SecretScannerV0._scan_text_bytes

    def _fail(self: secrets.SecretScannerV0, ref: str, *args: object):  # type: ignore[no-untyped-def]
        if ref == "capsule.yaml":
            raise OSError("read error")
        return real(self, ref, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(secrets.SecretScannerV0, "_scan_text_bytes", _fail)
    result = runner.invoke(app, ["redact", str(sealed)]) if unfinished else _force(sealed)
    assert result.exit_code != 0
    assert _snapshot(sealed) == before


# -- what the scan reads -------------------------------------------------------


def test_the_tool_permission_stream_is_redacted(cap: Path) -> None:
    (cap / "tool-permission-events.jsonl").write_text(
        json.dumps({"tool": "shell", "reason": _SECRET}) + "\n"
    )
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 0, result.output
    assert _SECRET not in (cap / "tool-permission-events.jsonl").read_text()
    proof = json.loads((cap / "redaction-proof.json").read_text())
    [target] = [t for t in proof["targets"] if t["ref"] == "tool-permission-events.jsonl"]
    assert (target["kind"], target["findings_count"]) == ("capsule-file", 1)


needs_permissions = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="file permissions do not bind"
)


@pytest.fixture
def shut() -> Iterator[Callable[[Path, int], None]]:
    """Take permissions from a folder, and give them back after the test."""
    closed: list[Path] = []

    def _shut(folder: Path, mode: int) -> None:
        folder.chmod(mode)
        closed.append(folder)

    yield _shut
    for folder in closed:
        folder.chmod(0o700)


def _private_folder(capsule: Path, name: str) -> Path:
    folder = capsule / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "kept.txt").write_text(f"key {_SECRET}\n")
    return folder


@needs_permissions
@pytest.mark.parametrize("mode", [0o000, 0o600], ids=["not-listable", "not-searchable"])
@pytest.mark.parametrize("name", ["outputs/private", "inputs", "outputs"])
def test_a_folder_that_cannot_be_read_stops_the_redaction(
    cap: Path, shut: Callable[[Path, int], None], name: str, mode: int
) -> None:
    folder = _private_folder(cap, name)
    before = _snapshot(cap)
    shut(folder, mode)
    result = runner.invoke(app, ["redact", str(cap)])
    folder.chmod(0o700)
    said = " ".join(result.output.split())
    assert result.exit_code == 2, result.output
    assert f"cannot read the folder {name}" in said
    assert "nothing was redacted" in said
    assert "re-redacted" not in said
    assert _snapshot(cap) == before


@needs_permissions
def test_the_name_of_an_unreadable_folder_is_not_said(
    cap: Path, log: Path, shut: Callable[[Path, int], None]
) -> None:
    folder = _private_folder(cap, f"outputs/{_SECRET}")
    shut(folder, 0o000)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 2, result.output
    assert "cannot read the folder" in result.output
    assert _SECRET not in result.output
    assert _SECRET not in log.read_text()


@needs_permissions
def test_is_file_answering_false_does_not_hide_a_folder(
    cap: Path, shut: Callable[[Path, int], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Path.is_file`` of an entry in a folder that cannot be searched, from Python 3.14."""
    real = Path.is_file

    def _is_file(self: Path) -> bool:
        try:
            return real(self)
        except PermissionError:
            return False

    monkeypatch.setattr(Path, "is_file", _is_file)
    folder = _private_folder(cap, "outputs/private")
    before = _snapshot(cap)
    shut(folder, 0o600)
    result = runner.invoke(app, ["redact", str(cap)])
    folder.chmod(0o700)
    assert result.exit_code == 2, result.output
    assert "cannot read the folder outputs/private" in " ".join(result.output.split())
    assert _snapshot(cap) == before


@needs_permissions
@pytest.mark.parametrize("mode", [0o000, 0o600], ids=["not-listable", "not-searchable"])
def test_a_capture_records_the_folder_it_could_not_read(
    cap: Path, shut: Callable[[Path, int], None], mode: int
) -> None:
    """The scan at the end of a capture goes on: the rest is redacted and the gap is said."""
    shut(_private_folder(cap, "outputs/private"), mode)
    scanner = secrets.SecretScannerV0(cap, "run-1")
    proof = scanner.residual_scan(scanner.scan_and_redact())
    assert _SECRET not in (cap / "trace.jsonl").read_text()
    [target] = [t for t in proof["targets"] if t["ref"] == "outputs/private"]
    assert target["skipped"] is True
    assert "not read" in target["skip_reason"]
    assert "outputs/private/kept.txt" not in [ref for ref, _kind in default_targets(cap)]


@needs_permissions
@pytest.mark.parametrize("mode", [0o000, 0o600], ids=["not-listable", "not-searchable"])
def test_a_capture_that_leaves_such_a_folder_is_finished(
    tmp_path: Path, log: Path, mode: int
) -> None:
    script = (
        'd="$NOVAFABRIC_CAPSULE_DIR/outputs/private" && mkdir -p "$d" && '
        f'echo kept > "$d/kept.txt" && chmod {mode:o} "$d"'
    )
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        ["sh", "-c", script], timeout_s=30
    )
    try:
        assert result.exit_code == 0
        assert (result.capsule_dir / "capsule.yaml").is_file()
        proof = json.loads((result.capsule_dir / "redaction-proof.json").read_text())
        [target] = [t for t in proof["targets"] if t["ref"] == "outputs/private"]
        assert target["skipped"] is True
    finally:
        (result.capsule_dir / "outputs" / "private").chmod(0o700)


# -- what a refused redaction records ------------------------------------------


def test_a_refused_force_unseal_records_no_redacted_files(sealed: Path, log: Path) -> None:
    _append(sealed / "trace.jsonl")  # the seal now fails, so it is not removed
    before = _snapshot(sealed)
    result = _force(sealed)
    assert result.exit_code == 2, result.output
    assert _snapshot(sealed) == before
    entry = json.loads(log.read_text().splitlines()[-1])
    assert entry["details"]["completed"] is False
    assert not entry["details"].get("redacted_files")
    assert not entry["details"].get("redacted_files_count")


# -- the earlier proof ---------------------------------------------------------


def _proof_text(**more: object) -> str:
    return json.dumps({"findings": [], "proof_id": "earlier", **more})


@pytest.mark.parametrize(
    ("first", "then", "extra"),
    [
        (_proof_text(), _proof_text(unsafe_skips=[{"finding_id": "f"}]), []),
        (_proof_text(), _proof_text(unsafe_skips=[{"finding_id": "f"}]),
         ["--clear-unsafe-skips", "--strategy-override", "aws-access-key-id:drop"]),
        (None, _proof_text(unsafe_skips=[{"finding_id": "f"}]), []),
        (_proof_text(), None, []),
    ],
    ids=["marked", "marked-while-clearing", "written", "removed"],
)
def test_a_proof_changed_during_the_scan_is_not_overwritten(
    cap: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: str | None,
    then: str | None,
    extra: list[str],
) -> None:
    proof = cap / "redaction-proof.json"
    if first is not None:
        proof.write_text(first)
    before = _snapshot(cap)

    def _change() -> None:
        if then is None:
            proof.unlink()
        else:
            proof.write_text(then)

    _during_the_artifacts(monkeypatch, _change)
    result = runner.invoke(app, ["redact", str(cap), *extra])
    assert result.exit_code == 2, result.output
    assert "changed while it was scanned" in " ".join(result.output.split())
    assert (proof.read_text() if proof.exists() else None) == then
    after = _snapshot(cap)
    after.pop("redaction-proof.json", None)
    before.pop("redaction-proof.json", None)
    assert after == before
