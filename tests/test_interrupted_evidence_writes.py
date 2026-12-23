"""A write of an evidence file that stops part way leaves the stored file whole."""

from __future__ import annotations

import multiprocessing
import os
import signal
import types
from collections.abc import Callable
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork and RLIMIT_FSIZE")


def _write_under_a_small_file_limit(write: Callable[[], object]) -> None:
    """Run *write* in a child whose files cannot grow past 16 bytes."""
    import resource

    def _child() -> None:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (16, 16))
        try:
            write()
        except OSError:
            pass
        os._exit(0)

    child = multiprocessing.get_context("fork").Process(target=_child)
    child.start()
    child.join(timeout=30)
    assert child.exitcode == 0


def test_interrupted_sigstore_bundle_write_keeps_the_stored_bundle(tmp_path: Path) -> None:
    from novafabric.trust.novaseal.sigstore_signer import SigstoreBundleStore

    SigstoreBundleStore.store_bundle("cap", {"a": 1}, tmp_path)

    _write_under_a_small_file_limit(
        lambda: SigstoreBundleStore.store_bundle("cap", {"a": "x" * 4096}, tmp_path)
    )

    assert SigstoreBundleStore.load_bundle("cap", tmp_path) == {"a": 1}


def test_interrupted_erasure_receipt_write_keeps_the_stored_receipt(tmp_path: Path) -> None:
    from novafabric.pii import erasure_queue

    record = types.SimpleNamespace(
        receipt={"k": "v"}, state="completed", request_id="req", subject_sha256="0" * 64
    )
    written = erasure_queue._write_receipt_file(tmp_path, record)  # type: ignore[arg-type]
    assert written is not None
    before = Path(written).read_bytes()
    record.receipt = {"k": "x" * 4096}

    _write_under_a_small_file_limit(
        lambda: erasure_queue._write_receipt_file(tmp_path, record)  # type: ignore[arg-type]
    )

    assert Path(written).read_bytes() == before


def test_interrupted_proof_seal_write_keeps_the_stored_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli import redact
    from novafabric.trust.novaseal import config, envelope

    profile = types.SimpleNamespace(profile="local", key_path=tmp_path, cert_path=tmp_path)
    monkeypatch.setattr(config, "load_signing_profile", lambda: profile)
    monkeypatch.setattr(envelope, "create_envelope", lambda *a, **k: b"old-seal")
    report = tmp_path / "proof.json"
    redact._try_seal_proof_report(report, b"{}")
    monkeypatch.setattr(envelope, "create_envelope", lambda *a, **k: b"x" * 4096)

    _write_under_a_small_file_limit(lambda: redact._try_seal_proof_report(report, b"{}"))

    assert report.with_suffix(".seal.json").read_bytes() == b"old-seal"


def test_a_report_that_is_not_sealed_keeps_no_earlier_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app
    from novafabric.compliance.pii.index import RedactionSubjectIndex
    from novafabric.trust.novaseal import config, envelope

    monkeypatch.setenv("NOVA_PII_PEPPER", "pepper")
    profile = types.SimpleNamespace(profile="local", key_path=tmp_path, cert_path=tmp_path)
    monkeypatch.setattr(config, "load_signing_profile", lambda: profile)
    monkeypatch.setattr(envelope, "create_envelope", lambda payload, *a, **k: payload)
    db = tmp_path / "idx.db"
    with RedactionSubjectIndex(db_path=db):
        pass
    report, seal = tmp_path / "proof.json", tmp_path / "proof.seal.json"
    command = ["subject-proof", "alice", "--db", str(db), "-o", str(report)]
    assert CliRunner().invoke(app, command).exit_code == 0
    before = (report.read_bytes(), seal.read_bytes())

    # A report write that stops part way keeps the previous pair.
    _write_under_a_small_file_limit(lambda: CliRunner().invoke(app, command))
    assert (report.read_bytes(), seal.read_bytes()) == before

    def _no_signer(*args: object, **kwargs: object) -> bytes:
        raise RuntimeError("no key")

    monkeypatch.setattr(envelope, "create_envelope", _no_signer)
    assert CliRunner().invoke(app, command).exit_code == 0
    assert report.read_bytes() != before[0]
    assert not seal.exists()
