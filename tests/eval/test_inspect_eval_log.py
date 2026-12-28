"""Inspect ``.eval`` archive import/export (experimental)."""

from __future__ import annotations

import hashlib
import json
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import Any

import pytest

from novafabric._capsule_fs import CapsuleLinkError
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


def test_sealed_capsule_is_left_untouched_and_an_unsealed_one_imports(tmp_path: Path) -> None:
    source = _write(tmp_path / "log.eval", _members())
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r\n", encoding="utf-8")
    (capsule / ".seal").mkdir()
    before = sorted(capsule.rglob("*"))
    with pytest.raises(InspectLogError, match="sealed"):
        import_eval_archive(source, capsule)
    assert sorted(capsule.rglob("*")) == before

    (capsule / ".seal").rmdir()
    report = import_eval_archive(source, capsule)
    assert report.ledger_path.is_file()
    assert (capsule / "scores.jsonl").is_file()


@pytest.mark.parametrize("linked", ["scores.jsonl", "extensions", "extensions/org.inspect"])
def test_a_link_in_the_capsule_is_refused_before_anything_is_written(
    tmp_path: Path, linked: str
) -> None:
    source = _write(tmp_path / "log.eval", _members())
    outside = tmp_path / "outside"
    outside.mkdir()
    capsule = tmp_path / "capsule"
    link = capsule / linked
    link.parent.mkdir(parents=True)
    link.symlink_to(outside / "target" if link.suffix else outside)
    before = sorted(capsule.rglob("*"))
    with pytest.raises(CapsuleLinkError, match="symlink"):
        import_eval_archive(source, capsule, include_content=True)
    assert sorted(capsule.rglob("*")) == before
    assert list(outside.iterdir()) == []


def test_a_capsule_root_that_is_a_link_is_refused(tmp_path: Path) -> None:
    source = _write(tmp_path / "log.eval", _members())
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "capsule"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(CapsuleLinkError, match="symlink"):
        import_eval_archive(source, link)
    assert list(real.iterdir()) == []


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


def test_ledger_records_mapping_version_log_version_and_every_member_digest(
    tmp_path: Path,
) -> None:
    source = _write(tmp_path / "log.eval", _members())
    capsule = tmp_path / "capsule"
    import_eval_archive(source, capsule)
    ledger = json.loads((capsule / EVAL_LEDGER_PATH).read_text())
    assert ledger["mapping_version"] == "1.0.0"
    assert ledger["provenance"]["log_version"] == 2
    assert ledger["complete"] is True
    with zipfile.ZipFile(source) as zf:
        for member in ledger["members"]:
            data = zf.read(member["name"])
            assert member["size"] == len(data)
            assert member["sha256"] == "sha256:" + hashlib.sha256(data).hexdigest()


def test_unfinished_run_is_marked_incomplete_and_start_version_is_checked(
    tmp_path: Path,
) -> None:
    start = json.loads(_members()["header.json"])
    capsule = tmp_path / "capsule"
    import_eval_archive(
        _write(tmp_path / "ok.eval", {"_journal/start.json": json.dumps(start).encode()}),
        capsule,
    )
    ledger = json.loads((capsule / EVAL_LEDGER_PATH).read_text())
    assert ledger["complete"] is False
    start["version"] = 3
    with pytest.raises(InspectLogError, match="unsupported Inspect log version 3"):
        import_eval_archive(
            _write(tmp_path / "v3.eval", {"_journal/start.json": json.dumps(start).encode()}),
            tmp_path / "other",
        )
    assert not (tmp_path / "other").exists()


def test_errored_unscored_and_superseded_members_are_reported(tmp_path: Path) -> None:
    members = _members()
    errored = {"id": "q2", "epoch": 1, "error": {"message": "boom"}, "scores": None}
    path = tmp_path / "log.eval"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("header.json", members["header.json"])
        zf.writestr("samples/q1_epoch_1.json", json.dumps({"id": "q1", "epoch": 1}))
        zf.writestr("samples/q1_epoch_1.json", members["samples/q1_epoch_1.json"])
        zf.writestr("samples/q2_epoch_1.json", json.dumps(errored))
    capsule = tmp_path / "capsule"
    import_eval_archive(path, capsule)
    ledger = json.loads((capsule / EVAL_LEDGER_PATH).read_text())
    assert [m["status"] for m in ledger["members"]] == [
        "mapped", "superseded", "mapped", "mapped"
    ]
    by_id = {s["id"]: s for s in ledger["samples"]}
    assert (by_id["q1"]["scored"], by_id["q1"]["errored"]) == (True, False)
    assert (by_id["q2"]["scored"], by_id["q2"]["errored"]) == (False, True)
    assert [s.value for s in read_scores(capsule / SCORES_FILENAME)] == ["C"]


def test_default_import_masks_a_secret_in_header_values(tmp_path: Path) -> None:
    secret = "AKIA" + "ABCDEFGHIJKLMNOP"
    header = json.loads(_members()["header.json"])
    header["eval"]["task_args"] = {"key": secret}
    members = _members()
    members["header.json"] = json.dumps(header).encode()
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", members), capsule)
    assert secret not in (capsule / EVAL_LEDGER_PATH).read_text()


def test_tampered_preserved_archive_is_refused_on_export(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", _members()), capsule, include_content=True)
    kept = capsule / EVAL_SOURCE_PATH
    kept.write_bytes(kept.read_bytes() + b"x")
    with pytest.raises(InspectLogError, match="does not match the import ledger"):
        export_eval_archive(capsule, tmp_path / "out.eval")
    assert not (tmp_path / "out.eval").exists()


def test_export_after_scores_changed_is_not_claimed_to_be_the_original(
    tmp_path: Path,
) -> None:
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", _members()), capsule, include_content=True)
    scores = capsule / SCORES_FILENAME
    scores.write_bytes(scores.read_bytes() + b"\n")
    assert export_eval_archive(capsule, tmp_path / "out.eval") is False


def test_compression_bomb_is_refused_before_inflating(tmp_path: Path) -> None:
    members = _members()
    members["samples/big.bin"] = b"\0" * (12 * 1024 * 1024)
    with pytest.raises(InspectLogError, match="compression ratio"):
        import_eval_archive(_write(tmp_path / "log.eval", members), tmp_path / "capsule")
    assert not (tmp_path / "capsule").exists()


def test_member_that_understates_its_size_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "log.eval"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("header.json", _members()["header.json"])
    raw = bytearray(path.read_bytes())
    real = len(_members()["header.json"])
    for sig, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        at = raw.index(sig)
        assert struct.unpack_from("<I", raw, at + offset)[0] == real
        struct.pack_into("<I", raw, at + offset, real - 10)
    path.write_bytes(bytes(raw))
    with pytest.raises(InspectLogError):
        import_eval_archive(path, tmp_path / "capsule")
    assert not (tmp_path / "capsule").exists()


def test_start_journal_beside_a_header_is_not_reported_as_mapped(tmp_path: Path) -> None:
    members = _members()
    members["_journal/start.json"] = members["header.json"]
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", members), capsule)
    ledger = json.loads((capsule / EVAL_LEDGER_PATH).read_text())
    status = {m["name"]: m["status"] for m in ledger["members"]}
    assert status["header.json"] == "mapped"
    assert status["_journal/start.json"] == "not-mapped"


def _synthesised(tmp_path: Path, members: dict[str, bytes]) -> tuple[dict[str, Any], Path]:
    """Import without content, export, and return the header and the exported archive."""
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", members), capsule)
    out = tmp_path / "out.eval"
    assert export_eval_archive(capsule, out) is False
    with zipfile.ZipFile(out) as zf:
        return json.loads(zf.read("header.json")), out


def test_synthesised_export_keeps_errored_and_unscored_samples(tmp_path: Path) -> None:
    members = _members()
    header = json.loads(members["header.json"])
    header["results"] = {"total_samples": 4, "completed_samples": 2, "scores": []}
    members["header.json"] = json.dumps(header).encode()
    errored = {"id": "q2", "epoch": 1, "error": {"message": "boom"}}
    members["samples/q2_epoch_1.json"] = json.dumps(errored).encode()
    members["samples/q3_epoch_1.json"] = json.dumps({"id": "q3", "epoch": 1}).encode()

    exported, out = _synthesised(tmp_path, members)
    with zipfile.ZipFile(out) as zf:
        samples = {s["id"]: s for s in json.loads(zf.read("summaries.json"))}
        failed = json.loads(zf.read("samples/q2_epoch_1.json"))
        unscored = json.loads(zf.read("samples/q3_epoch_1.json"))

    assert sorted(samples) == ["q1", "q2", "q3"]
    assert exported["results"]["total_samples"] == 4
    assert exported["results"]["completed_samples"] == 2
    assert "not copied" in failed["error"]["message"]
    assert "boom" not in json.dumps(failed)
    assert samples["q2"]["error"] == failed["error"]["message"]
    assert unscored["scores"] == {}
    assert "error" not in unscored


def test_synthesised_export_counts_errored_samples_without_original_totals(
    tmp_path: Path,
) -> None:
    members = _members()
    header = json.loads(members["header.json"])
    del header["results"]
    members["header.json"] = json.dumps(header).encode()
    members["samples/q2_epoch_1.json"] = b'{"id": "q2", "epoch": 1, "error": {}}'
    exported, _ = _synthesised(tmp_path, members)
    assert exported["results"]["total_samples"] == 2
    assert exported["results"]["completed_samples"] == 1


@pytest.mark.parametrize(
    ("member", "status", "expected"),
    [
        ("header.json", "error", "error"),
        ("header.json", "cancelled", "cancelled"),
        ("header.json", "success", "success"),
        ("header.json", "anything else", "started"),
        ("_journal/start.json", None, "started"),
    ],
)
def test_synthesised_export_keeps_the_run_status(
    tmp_path: Path, member: str, status: str | None, expected: str
) -> None:
    members = _members()
    header = json.loads(members.pop("header.json"))
    header["status"] = status
    if status is None:
        del header["status"]
    members[member] = json.dumps(header).encode()
    exported, _ = _synthesised(tmp_path, members)
    assert exported["status"] == expected


def test_synthesised_export_accepts_a_sample_id_with_a_slash(tmp_path: Path) -> None:
    members = _members()
    sample = json.loads(members.pop("samples/q1_epoch_1.json"))
    sample["id"] = "HumanEval/0"
    members["samples/HumanEval/0_epoch_1.json"] = json.dumps(sample).encode()
    _, out = _synthesised(tmp_path, members)
    again = import_eval_archive(out, tmp_path / "again")
    ledger = json.loads(again.ledger_path.read_text())
    assert [s["id"] for s in ledger["samples"]] == ["HumanEval/0"]


def test_synthesised_export_refuses_a_ledger_id_that_climbs(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", _members()), capsule)
    path = capsule / EVAL_LEDGER_PATH
    ledger = json.loads(path.read_text())
    ledger["samples"][0]["id"] = "a/../../b"
    path.write_text(json.dumps(ledger))
    with pytest.raises(InspectLogError, match="cannot name a member"):
        export_eval_archive(capsule, tmp_path / "out.eval")
    assert not (tmp_path / "out.eval").exists()


def _name_not_utf8(raw: bytes, *, header: bytes, flags_at: int, name_at: int) -> bytes:
    """The first *header* claims its name is UTF-8 and it is not."""
    at = raw.index(header)
    out = bytearray(raw)
    struct.pack_into("<H", out, at + flags_at, 0x800)
    out[at + name_at] = 0xFF
    return bytes(out)


@pytest.mark.parametrize(
    "header, flags_at, name_at",
    [(b"PK\x01\x02", 8, 46), (b"PK\x03\x04", 6, 30)],
    ids=["directory", "local-header"],
)
def test_a_member_name_that_is_not_utf8_is_refused(
    tmp_path: Path, header: bytes, flags_at: int, name_at: int
) -> None:
    src = _write(tmp_path / "a.eval", _members())
    src.write_bytes(
        _name_not_utf8(src.read_bytes(), header=header, flags_at=flags_at, name_at=name_at)
    )

    with pytest.raises(InspectLogError):
        import_eval_archive(src, tmp_path / "cap")


def test_a_damaged_zstandard_member_is_refused(tmp_path: Path) -> None:
    """Python 3.14 reads method 93 itself and raises its own ``ZstdError``."""
    src = tmp_path / "a.eval"
    src.write_bytes(_zstd_zip("header.json", b"{}", b"not a zstandard frame"))

    with pytest.raises(InspectLogError):
        import_eval_archive(src, tmp_path / "cap")


def test_aggregates_of_one_scorer_stay_apart_through_an_archive(tmp_path: Path) -> None:
    members = _members()
    header = json.loads(members["header.json"])
    header["results"]["scores"] = [
        {
            "name": "match",
            "scorer": "match",
            "reducer": reducer,
            "metrics": {"accuracy": {"name": "accuracy", "value": value}},
        }
        for reducer, value in (("mean", 0.5), ("max", 1.0))
    ]
    members["header.json"] = json.dumps(header).encode()
    capsule = tmp_path / "capsule"
    import_eval_archive(_write(tmp_path / "log.eval", members), capsule)
    aggregates = [s for s in read_scores(capsule / SCORES_FILENAME) if s.subject_kind == "capsule"]
    assert [(s.name, s.value) for s in aggregates] == [
        ("match[mean]/accuracy", 0.5),
        ("match[max]/accuracy", 1.0),
    ]
    out = tmp_path / "out.eval"
    assert export_eval_archive(capsule, out) is False
    with zipfile.ZipFile(out) as zf:
        exported = json.loads(zf.read("header.json"))["results"]["scores"]
    assert [
        (e["name"], e["scorer"], e.get("reducer"), e["metrics"]["accuracy"]["value"])
        for e in exported[:2]
    ] == [("match", "match", "mean", 0.5), ("match", "match", "max", 1.0)]
    assert [e["name"] for e in exported[2:]] == ["match~computed"]
