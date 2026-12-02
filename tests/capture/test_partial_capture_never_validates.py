"""A capsule whose capture stopped part way never passes as a finished one (epic #273).

Resilience gate for two failures no signal handler or ``except`` can soften:

* **SIGKILL of the ``nova capture`` process** -- during the workload, during
  finalization, or half-way through writing the seal. Nothing in the process runs
  afterwards, so the capsule directory is whatever was on disk at that instant.
* **A full disk (ENOSPC) while the capsule is written** -- simulated by making one
  write fail half-way, never by filling a real disk.

``capsule.yaml`` has to exist before finalization (lineage, the C2PA marker and the
OTel spans read it), so its first write carries ``metadata.capture_incomplete`` and
only the final manifest drops it. Pinned here:

* a capsule left by any of these stops fails ``nova validate`` and ``nova verify``
  (exit 1) with a message saying the capture did not finish -- never ``✓ Valid``;
* a failed write surfaces as an error (``OSError`` from the orchestrator, one line
  and exit 1 from ``nova capture``), leaves no temporary file behind, and never
  leaves a truncated ``capsule.yaml`` (whole-file writes are replace-by-rename);
* a capture that finishes carries no marker and validates.
"""

from __future__ import annotations

import datetime
import errno
import json
import os
import signal
import subprocess
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric._capsule_incomplete import (
    CAPSULE_STREAM_FILES,
    CAPTURE_INCOMPLETE_KEY,
    capture_incomplete_note,
    incomplete_capsule_kind,
    manifest_marks_incomplete,
)
from novafabric.capture import capsule as capsule_mod
from novafabric.capture.event_recorder import set_current_recorder
from novafabric.capture.finalize import write_redacted_manifest
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.capture.secrets import SecretScannerV0
from novafabric.cli.main import app

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals and rename")

_OK_WORKLOAD = [sys.executable, "-c", "print('ok')"]


@pytest.fixture(autouse=True)
def _no_stale_recorder() -> Iterator[None]:
    """A capture that raised never cleared the process-wide recorder; do it here."""
    yield
    set_current_recorder(None)


def _only_capsule(base: Path) -> Path:
    (capsule,) = [p for p in base.iterdir() if p.is_dir()]
    return capsule


def _manifest(capsule: Path) -> dict[str, Any]:
    loaded = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _validate(capsule: Path) -> Any:
    result = CliRunner().invoke(app, ["validate", str(capsule)])
    # exit 1 is also what an uncaught exception gives: insist on a deliberate exit.
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result


def _verify(capsule: Path, *extra: str) -> Any:
    result = CliRunner().invoke(app, ["verify", str(capsule), *extra])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result


def _flat(text: str) -> str:
    return " ".join(text.split())


def _assert_fails_as_incomplete(capsule: Path) -> None:
    validated = _validate(capsule)
    assert validated.exit_code == 1, validated.output
    assert "Valid capsule" not in validated.output
    assert "incomplete" in _flat(validated.output) or "did not finish" in _flat(validated.output)

    verified = _verify(capsule)
    assert verified.exit_code == 1, verified.output
    assert "incomplete capsule" in _flat(verified.output), verified.output

    as_json = _verify(capsule, "--json")
    assert as_json.exit_code == 1, as_json.output
    payload = json.loads(as_json.output)
    assert payload["valid"] is False
    assert payload["capture_incomplete"] is True


def _assert_no_temp_files(capsule: Path) -> None:
    leftovers = [p.name for p in capsule.rglob("*") if ".nf-tmp-" in p.name]
    assert leftovers == [], leftovers


# ── the marker itself ────────────────────────────────────────────────────────


class _RecordingWriter:
    def __init__(self) -> None:
        self.writes: dict[str, str] = {}

    def write_text(self, name: str, content: str) -> None:
        self.writes[name] = content


def test_only_the_first_manifest_write_carries_the_marker(tmp_path: Path) -> None:
    manifest = {"run_id": "r1", "status": "success", "metadata": {"team": "a"}}
    writer = _RecordingWriter()
    returned, _proof = write_redacted_manifest(
        manifest,
        scanner=SecretScannerV0(capsule_dir=tmp_path, run_id="r1"),
        proof={},
        writer=writer,
        run_id="r1",
    )
    written = yaml.safe_load(writer.writes["capsule.yaml"])
    assert capture_incomplete_note(written) is not None
    assert written["metadata"]["team"] == "a"  # a caller's labels are kept
    # The manifest finalization goes on to write (and seal) does not carry it.
    assert capture_incomplete_note(returned) is None
    assert CAPTURE_INCOMPLETE_KEY not in (returned.get("metadata") or {})
    assert manifest == {"run_id": "r1", "status": "success", "metadata": {"team": "a"}}


@pytest.mark.parametrize("value", [None, {}, {"metadata": None}, {"metadata": "x"}, "str"])
def test_the_marker_reader_never_raises(value: Any) -> None:
    assert capture_incomplete_note(value) is None


def test_a_finished_capture_carries_no_marker_and_validates(tmp_path: Path) -> None:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(_OK_WORKLOAD)
    manifest = _manifest(result.capsule_dir)
    assert CAPTURE_INCOMPLETE_KEY not in (manifest.get("metadata") or {})
    assert "evidence_digests" in manifest
    validated = _validate(result.capsule_dir)
    assert validated.exit_code == 0, validated.output
    assert "Valid capsule" in validated.output
    _assert_no_temp_files(result.capsule_dir)


# ── SIGKILL of the capture process (a real kill, nothing runs afterwards) ─────

_KILL_DRIVER = textwrap.dedent(
    """
    import os, signal, sys
    from pathlib import Path
    from novafabric.capture import finalize, orchestrator

    base, point = Path(sys.argv[1]), sys.argv[2]

    def die(*_args, **_kwargs):
        os.kill(os.getpid(), signal.SIGKILL)

    command = [sys.executable, "-c", "print('ok')"]
    if point == "workload":
        # The workload kills nova capture (its parent) while it runs.
        command = [sys.executable, "-c",
                   "import os, signal; os.kill(os.getppid(), signal.SIGKILL)"]
    elif point == "finalization":
        # After capsule.yaml, env.lock, the streams and redaction-proof.json, before
        # the final manifest is written.
        orchestrator._evidence_digests = die
    elif point == "seal":
        # The final manifest is written; the seal is half on disk.
        real = finalize.replace_capsule_file

        def replace(root, rel, data, **kwargs):
            if str(rel).endswith("log-entry.json"):
                die()
            return real(root, rel, data, **kwargs)

        finalize.replace_capsule_file = replace
    orchestrator.CaptureOrchestrator(base_dir=base).run(command)
    """
)


def _killed_capture(tmp_path: Path, point: str) -> Path:
    base = tmp_path / "runs"
    env = {k: v for k, v in os.environ.items() if k != "NOVAFABRIC_CAPSULE_DIR"}
    driver = subprocess.run(
        [sys.executable, "-c", _KILL_DRIVER, str(base), point],
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert driver.returncode == -signal.SIGKILL, driver.stderr.decode(errors="replace")
    return _only_capsule(base)


def test_sigkill_during_the_workload_leaves_an_incomplete_capsule(tmp_path: Path) -> None:
    capsule = _killed_capture(tmp_path, "workload")
    assert not (capsule / "capsule.yaml").exists()
    _assert_fails_as_incomplete(capsule)


def test_sigkill_during_finalization_leaves_an_incomplete_capsule(tmp_path: Path) -> None:
    capsule = _killed_capture(tmp_path, "finalization")
    manifest = _manifest(capsule)  # a whole, parseable manifest -- never a torn one
    assert capture_incomplete_note(manifest) is not None
    assert "evidence_digests" not in manifest
    # Everything else a finished capsule has is on disk: only the marker tells.
    for name in ("env.lock", "redaction-proof.json", "trace.jsonl"):
        assert (capsule / name).is_file(), name
    _assert_fails_as_incomplete(capsule)


def test_a_plain_directory_is_not_a_capsule(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    validated = _validate(empty)
    assert validated.exit_code == 1, validated.output
    assert "not a capsule" in _flat(validated.output)


# ── SIGKILL while the seal is written (a signing profile is configured) ──────


@pytest.fixture()
def seal_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A local NovaSeal signing profile (self-signed P-256, no TSA)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "seal.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Partial-Capture-Test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "seal.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    config_path = tmp_path / "novaseal.yaml"
    config_path.write_text(
        f"profile: local\nkey_path: {key_path}\ncert_path: {cert_path}\n"
        f"tsa_url: \nmerkle_db: {tmp_path / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config_path))
    return config_path


def test_sigkill_while_sealing_never_verifies(tmp_path: Path, seal_config: Path) -> None:
    capsule = _killed_capture(tmp_path, "seal")
    assert (capsule / ".seal" / "manifest.dsse").is_file()
    assert not (capsule / ".seal" / "log-entry.json").exists()
    # The evidence and its final manifest were complete before the seal began ...
    assert capture_incomplete_note(_manifest(capsule)) is None
    # ... but a half-written seal is not a seal.
    verified = _verify(capsule, "--seal-config", str(seal_config))
    assert verified.exit_code == 1, verified.output


def test_a_finished_sealed_capture_verifies(tmp_path: Path, seal_config: Path) -> None:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(_OK_WORKLOAD)
    assert result.sealed is True
    verified = _verify(result.capsule_dir, "--seal-config", str(seal_config))
    assert verified.exit_code == 0, verified.output


# ── ENOSPC part-way through a capsule write (deterministic, no real disk fill) ─


def _enospc_on(monkeypatch: pytest.MonkeyPatch, target: str, nth: int = 1) -> Callable[[], int]:
    """Make the *nth* capsule-writer write of *target* fail with ENOSPC half-way.

    The real atomic replace runs: the first half of the bytes reaches its
    temporary file, then the write raises, as a filesystem that fills up does.
    Every other write (and every read by ``nova validate``/``nova verify``) is
    untouched, so the patch never needs undoing mid-test.
    """
    real = capsule_mod.replace_capsule_file
    seen = {"calls": 0}

    def replace(root: Path, rel: Any, data: Any, **kwargs: Any) -> None:
        if str(rel) == target:
            seen["calls"] += 1
            if seen["calls"] == nth:
                payload = bytes(data)

                def chunks() -> Iterator[bytes]:
                    yield payload[: len(payload) // 2]
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

                return real(root, rel, chunks(), **kwargs)
        return real(root, rel, data, **kwargs)

    monkeypatch.setattr(capsule_mod, "replace_capsule_file", replace)
    return lambda: seen["calls"]


@pytest.mark.parametrize(
    ("target", "nth"),
    [
        ("capsule.yaml", 1),  # the first manifest write
        ("redaction-proof.json", 1),  # mid-finalization
        ("capsule.yaml", 2),  # the final manifest write
    ],
    ids=["first-manifest", "redaction-proof", "final-manifest"],
)
def test_enospc_surfaces_and_the_capsule_never_validates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str, nth: int
) -> None:
    calls = _enospc_on(monkeypatch, target, nth)
    base = tmp_path / "runs"
    with pytest.raises(OSError) as raised:
        CaptureOrchestrator(base_dir=base).run(_OK_WORKLOAD)
    assert raised.value.errno == errno.ENOSPC
    assert calls() == nth  # the failure was injected where intended

    capsule = _only_capsule(base)
    _assert_no_temp_files(capsule)
    if (capsule / "capsule.yaml").exists():
        manifest = _manifest(capsule)  # never a truncated manifest
        assert capture_incomplete_note(manifest) is not None
        assert "evidence_digests" not in manifest
    else:
        assert (target, nth) == ("capsule.yaml", 1)
    _assert_fails_as_incomplete(capsule)


def test_nova_capture_reports_a_full_disk_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enospc_on(monkeypatch, "capsule.yaml", nth=2)
    base = tmp_path / "runs"
    result = CliRunner().invoke(
        app, ["capture", "--no-daemon", "--output-dir", str(base), "--", *_OK_WORKLOAD]
    )
    assert isinstance(result.exception, SystemExit), result.exception  # not a traceback
    assert result.exit_code == 1, result.output
    out = _flat(result.output)
    assert "No space left on device" in out
    assert f"errno {errno.ENOSPC}" in out
    assert "Capsule written" not in out
    _assert_fails_as_incomplete(_only_capsule(base))


def test_nova_capture_does_not_swallow_other_os_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = capsule_mod.replace_capsule_file

    def replace(root: Path, rel: Any, data: Any, **kwargs: Any) -> None:
        if str(rel) == "redaction-proof.json":
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real(root, rel, data, **kwargs)

    monkeypatch.setattr(capsule_mod, "replace_capsule_file", replace)
    result = CliRunner().invoke(
        app,
        ["capture", "--no-daemon", "--output-dir", str(tmp_path / "runs"), "--", *_OK_WORKLOAD],
    )
    assert isinstance(result.exception, OSError)
    assert result.exception.errno == errno.EIO


# ── one definition of "incomplete", shared by every reader ───────────────────


@pytest.mark.parametrize("stream", CAPSULE_STREAM_FILES)
def test_validate_and_verify_agree_on_a_capsule_with_one_stream(
    tmp_path: Path, stream: str
) -> None:
    capsule = tmp_path / "01CAPSULE"
    capsule.mkdir()
    (capsule / stream).write_text("")
    assert incomplete_capsule_kind(capsule) == "no-manifest"
    _assert_fails_as_incomplete(capsule)


def test_the_kind_is_none_for_a_plain_or_missing_directory(tmp_path: Path) -> None:
    assert incomplete_capsule_kind(tmp_path) is None
    assert incomplete_capsule_kind(tmp_path / "missing") is None


def _marked_capsule(base: Path, run_id: str = "01MARKED") -> Path:
    """A capsule exactly as capture leaves it before finalization (real writer)."""
    writer = capsule_mod.CapsuleWriter(run_id=run_id, base_dir=base)
    writer.open()
    write_redacted_manifest(
        {"run_id": run_id, "status": "success", "created_at": "2026-12-02T10:00:00+00:00"},
        scanner=SecretScannerV0(capsule_dir=writer.capsule_dir, run_id=run_id),
        proof={},
        writer=writer,
        run_id=run_id,
    )
    return writer.capsule_dir


def test_the_list_prefilter_matches_what_capture_writes(tmp_path: Path) -> None:
    capsule = _marked_capsule(tmp_path)
    assert manifest_marks_incomplete(capsule, prefilter=True)
    assert manifest_marks_incomplete(capsule)
    assert incomplete_capsule_kind(capsule) == "marker"


def test_a_reformatted_marked_manifest_is_still_caught_without_the_prefilter(
    tmp_path: Path,
) -> None:
    capsule = _marked_capsule(tmp_path)
    manifest = _manifest(capsule)
    (capsule / "capsule.yaml").write_text(yaml.dump(manifest, indent=4))
    assert manifest_marks_incomplete(capsule)  # single-capsule commands parse it
    _assert_fails_as_incomplete(capsule)


def test_a_finished_capsule_is_never_flagged(tmp_path: Path) -> None:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(_OK_WORKLOAD)
    assert incomplete_capsule_kind(result.capsule_dir) is None
    assert not manifest_marks_incomplete(result.capsule_dir, prefilter=True)


def test_diff_and_replay_warn_on_an_incomplete_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enospc_on(monkeypatch, "capsule.yaml", nth=2)
    base = tmp_path / "runs"
    with pytest.raises(OSError):
        CaptureOrchestrator(base_dir=base).run(_OK_WORKLOAD)
    capsule = _only_capsule(base)
    runner = CliRunner()

    diffed = runner.invoke(app, ["diff", str(capsule), str(capsule), "--json"])
    assert diffed.exception is None or isinstance(diffed.exception, SystemExit), diffed.output
    assert "incomplete capsule" in _flat(diffed.stderr), diffed.output
    assert "incomplete capsule" not in diffed.stdout  # the JSON result stays clean

    replayed = runner.invoke(app, ["replay", "--dry-run", str(capsule)])
    assert replayed.exception is None or isinstance(replayed.exception, SystemExit), replayed.output
    assert "incomplete capsule" in _flat(replayed.stderr), replayed.output


def test_diff_says_nothing_extra_for_finished_capsules(tmp_path: Path) -> None:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(_OK_WORKLOAD)
    diffed = CliRunner().invoke(app, ["diff", str(result.capsule_dir), str(result.capsule_dir)])
    assert "incomplete capsule" not in diffed.output
