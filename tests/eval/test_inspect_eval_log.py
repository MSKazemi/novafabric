"""Inspect ``.eval`` archive import/export (experimental)."""

from __future__ import annotations

import json
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest

from novafabric.eval.inspect_eval_log import (
    EVAL_LEDGER_PATH,
    EVAL_SOURCE_PATH,
    ArchiveLimits,
    SecretsFoundError,
    export_eval_archive,
    import_eval_archive,
)
from novafabric.eval.inspect_interop import InspectLogError
from novafabric.eval.scores import SCORES_FILENAME, read_scores

_PROMPT = "what is the capital of France"


def _members(secret: str = "") -> dict[str, bytes]:
    header = {
        "version": 2,
        "status": "success",
        "eval": {
            "task": "demo/task",
            "created": "2026-01-01T00:00:00+00:00",
            "model": "mockllm/model",
            "dataset": {"name": "demo"},
            "config": {},
        },
        "plan": {"name": "plan", "steps": []},
        "results": {"total_samples": 1, "completed_samples": 1, "scores": []},
    }
    sample = {
        "id": "q1",
        "epoch": 1,
        "input": _PROMPT,
        "target": "Paris",
        "messages": [{"role": "user", "content": _PROMPT}],
        "events": [{"event": "info", "data": secret}],
        "events_data": {"messages": [_PROMPT]},
        "scores": {"match": {"value": "C", "answer": "Paris"}},
    }
    return {
        "header.json": json.dumps(header).encode(),
        "samples/q1_epoch_1.json": json.dumps(sample).encode(),
        "reductions.json": b"[]",
    }


def _write(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def test_default_import_names_every_member_and_copies_no_transcript(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    report = import_eval_archive(_write(tmp_path / "log.eval", _members()), capsule)
    assert (report.member_count, report.sample_count) == (3, 1)
    assert [s.value for s in read_scores(capsule / SCORES_FILENAME)] == ["C"]
    ledger_text = (capsule / EVAL_LEDGER_PATH).read_text()
    assert _PROMPT not in ledger_text
    ledger = json.loads(ledger_text)
    assert {m["name"]: m["status"] for m in ledger["members"]} == {
        "header.json": "mapped",
        "samples/q1_epoch_1.json": "mapped",
        "reductions.json": "not-mapped",
    }
    for field in ("input", "messages", "events", "events_data"):
        assert f"samples/q1_epoch_1.json:{field}" in ledger["omitted"]
    assert "header.json:plan" in ledger["omitted"]
    assert not (capsule / EVAL_SOURCE_PATH).exists()


def test_preserved_content_round_trips_byte_for_byte(tmp_path: Path) -> None:
    source = _write(tmp_path / "log.eval", _members())
    capsule = tmp_path / "capsule"
    import_eval_archive(source, capsule, include_content=True)
    out = tmp_path / "out.eval"
    assert export_eval_archive(capsule, out) is True
    assert out.read_bytes() == source.read_bytes()


def test_export_without_content_is_synthesised_with_original_identity(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", _members()), capsule)
    out = tmp_path / "out.eval"
    assert export_eval_archive(capsule, out) is False
    with zipfile.ZipFile(out) as zf:
        header = json.loads(zf.read("header.json"))
        sample = json.loads(zf.read("samples/q1_epoch_1.json"))
    assert header["eval"]["task"] == "demo/task"
    assert header["eval"]["metadata"]["dev.novafabric.synthesised_from_scores"] is True
    assert sample["input"] == ""
    assert sample["scores"]["match"]["value"] == "C"
    again = import_eval_archive(out, tmp_path / "again")
    # Export adds computed aggregates (capsule-level); the per-sample subjects round-trip.
    assert [s.subject for s in again.result.scores if s.subject_kind == "span"] == [
        s.subject for s in read_scores(capsule / SCORES_FILENAME) if s.subject_kind == "span"
    ]


def test_secret_blocks_content_preservation_and_writes_nothing(tmp_path: Path) -> None:
    source = _write(tmp_path / "log.eval", _members(secret="AKIA" + "ABCDEFGHIJKLMNOP"))
    capsule = tmp_path / "capsule"
    with pytest.raises(SecretsFoundError):
        import_eval_archive(source, capsule, include_content=True)
    assert not capsule.exists()
    import_eval_archive(source, capsule)  # without content it still imports


@pytest.mark.parametrize(
    ("members", "match"),
    [
        ({"header.json": b'{"version": 99, "eval": {}}'}, "unsupported"),
        ({"other.json": b"{}"}, "neither"),
        ({"header.json": b"not json"}, "not valid JSON"),
        ({"../evil.json": b"{}"}, "unsafe member name"),
        ({"samples/a_epoch_1.json": b'{"id": "b", "epoch": 1}'}, "do not match"),
    ],
)
def test_bad_archives_are_refused(
    tmp_path: Path, members: dict[str, bytes], match: str
) -> None:
    source = _write(tmp_path / "log.eval", members)
    with pytest.raises(InspectLogError, match=match):
        import_eval_archive(source, tmp_path / "capsule")
    assert not (tmp_path / "capsule").exists()


def test_not_a_zip_oversize_sealed_and_repeat_are_refused(tmp_path: Path) -> None:
    junk = tmp_path / "junk.eval"
    junk.write_bytes(b"junk")
    with pytest.raises(InspectLogError, match="ZIP"):
        import_eval_archive(junk, tmp_path / "c1")
    source = _write(tmp_path / "log.eval", _members())
    with pytest.raises(InspectLogError, match="larger than"):
        import_eval_archive(source, tmp_path / "c2", limits=ArchiveLimits(max_member_bytes=8))
    sealed = tmp_path / "sealed"
    (sealed / ".seal").mkdir(parents=True)
    with pytest.raises(InspectLogError, match="sealed"):
        import_eval_archive(source, sealed)
    import_eval_archive(source, tmp_path / "c3")
    with pytest.raises(InspectLogError, match="already"):
        import_eval_archive(source, tmp_path / "c3")


def _zstd_zip(name: str, data: bytes, compressed: bytes) -> bytes:
    """A one-member ZIP using method 93, which Python before 3.14 cannot write."""
    raw, crc = name.encode(), zlib.crc32(data)
    sizes = (crc, len(compressed), len(data))
    local = struct.pack("<4s5H3I2H", b"PK\x03\x04", 63, 0, 93, 0, 33, *sizes, len(raw), 0)
    central = struct.pack(
        "<4s6H3I5H2I", b"PK\x01\x02", 63, 63, 0, 93, 0, 33, *sizes, len(raw), 0, 0, 0, 0, 0, 0
    )
    body = local + raw + compressed
    directory = central + raw
    end = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 1, 1, len(directory), len(body), 0)
    return body + directory + end


def test_zstandard_member_is_read(tmp_path: Path) -> None:
    zstandard = pytest.importorskip("zstandard")
    data = _members()["header.json"]
    source = tmp_path / "log.eval"
    source.write_bytes(
        _zstd_zip("header.json", data, zstandard.ZstdCompressor().compress(data))
    )
    report = import_eval_archive(source, tmp_path / "capsule")
    assert report.result.provenance.task == "demo/task"


def test_signed_bundle_over_an_imported_eval_verifies_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture.orchestrator import CaptureOrchestrator
    from novafabric.evidence.bundle import EvidenceBundleBuilder
    from novafabric.evidence.bundle_verify import verify_bundle_archive
    from novafabric.evidence.signing import LocalSigner, generate_keypair

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(name, raising=False)
    capsule = (
        CaptureOrchestrator(base_dir=tmp_path / "runs")
        .run(command=[sys.executable, "-c", "print('hi')"])
        .capsule_dir
    )
    import_eval_archive(
        _write(tmp_path / "log.eval", _members()), capsule, include_content=True
    )
    private, _ = generate_keypair(tmp_path / "keys")
    signer = LocalSigner(private)
    bundle = EvidenceBundleBuilder(capsule, signer, tmp_path / "bundle.zip").build()
    with zipfile.ZipFile(bundle) as zf:
        outcome: Any = verify_bundle_archive(zf, trusted_public_pems=[signer.public_pem])
        assert f"run-capsule/{EVAL_SOURCE_PATH}" in zf.namelist()
    assert outcome.fully_verified
