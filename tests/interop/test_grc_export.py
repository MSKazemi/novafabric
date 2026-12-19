"""GRC export of Evidence Bundle verification results (no network, no platform calls).

Bundles come from the real builder over a real captured capsule; the expected CSV
header is pinned as the recorded import contract.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from seal.test_verify_unreadable_members import DAMAGE

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.bundle_verify import load_trusted_public_keys
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.interop.grc_export import (
    CSV_COLUMNS,
    MAX_LIST_ITEMS,
    SCHEMA_VERSION,
    GrcExportError,
    GrcVerificationRecord,
    build_grc_record,
    render_grc_export,
    write_grc_export,
)

WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

RECORDED_HEADER = (
    "schema_version,evaluated_at,bundle_file,bundle_sha256,status,bundle_id,created_at,"
    "run_ids,signer_trust,signer_fingerprints,members_signed,declared_control_ids,"
    "not_checked,problem_count,problems"
)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("grc-export")
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        capsule = (
            CaptureOrchestrator(base_dir=root / "runs")
            .run(command=[sys.executable, "-c", "print('hi')"])
            .capsule_dir
        )
        priv, pub = generate_keypair(root / "keys")
        bundle = EvidenceBundleBuilder(capsule, LocalSigner(priv), root / "b.zip").build()
        _, other_pub = generate_keypair(root / "other-keys")
    finally:
        mp.undo()
    return {
        "bundle": bundle,
        "trusted": load_trusted_public_keys(pub),
        "other": load_trusted_public_keys(other_pub),
    }


def test_trusted_signer_passes(built: dict[str, Any]) -> None:
    record = build_grc_record(
        built["bundle"],
        trusted_public_pems=built["trusted"],
        control_ids=["CTL-1"],
        evaluated_at=WHEN,
    )
    assert record.status == "passed"
    assert record.signer_trust == "anchored"
    assert record.members_signed is True
    assert record.run_ids and record.bundle_id
    assert record.problems == []
    assert record.declared_control_ids == ["CTL-1"]
    assert record.evaluated_at == "2026-01-02T03:04:05+00:00"
    expected = hashlib.sha256(built["bundle"].read_bytes()).hexdigest()
    assert record.bundle_sha256 == f"sha256:{expected}"
    assert record.bundle_file == "b.zip"
    assert str(built["bundle"].parent) not in record.model_dump_json()


def test_without_a_trusted_key_it_is_inconclusive(built: dict[str, Any]) -> None:
    record = build_grc_record(built["bundle"])
    assert record.status == "inconclusive"
    assert record.signer_trust == "unanchored"


def test_another_signer_fails(built: dict[str, Any]) -> None:
    record = build_grc_record(built["bundle"], trusted_public_pems=built["other"])
    assert record.status == "failed"
    assert record.signer_trust == "untrusted"
    assert record.bundle_id is None
    assert record.problem_count > 0


def test_edited_member_fails(built: dict[str, Any], tmp_path: Path) -> None:
    edited = tmp_path / "edited.zip"
    with zipfile.ZipFile(built["bundle"]) as src, zipfile.ZipFile(edited, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            dst.writestr(name, b"edited" if name == "README.md" else data)
    record = build_grc_record(edited, trusted_public_pems=built["trusted"])
    assert record.status == "failed"
    assert any("README.md" in p for p in record.problems)


def test_hostile_member_names_are_bounded(built: dict[str, Any], tmp_path: Path) -> None:
    noisy = tmp_path / "noisy.zip"
    noisy.write_bytes(built["bundle"].read_bytes())
    with zipfile.ZipFile(noisy, "a") as zf:
        for i in range(MAX_LIST_ITEMS + 5):
            zf.writestr(f"x\n{i}", b"")
    record = build_grc_record(noisy, trusted_public_pems=built["trusted"])
    assert record.status == "failed"
    assert record.problem_count > MAX_LIST_ITEMS
    assert len(record.problems) == MAX_LIST_ITEMS
    assert not any("\n" in p for p in record.problems)


@pytest.mark.parametrize("content", [b"not a zip", b""])
def test_unreadable_bundle_is_an_error(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bad.zip"
    path.write_bytes(content)
    record = build_grc_record(path)
    assert record.status == "error"
    assert record.problem_count == 1


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("member", ["manifest.json", "README.md"])
def test_an_unreadable_member_is_a_record_not_an_exception(
    built: dict[str, Any], tmp_path: Path, member: str, damage: str
) -> None:
    bad = tmp_path / "bad.zip"
    bad.write_bytes(DAMAGE[damage](built["bundle"].read_bytes(), member))

    record = build_grc_record(bad, trusted_public_pems=built["trusted"])

    assert record.status in {"error", "failed"}
    assert record.problems
    assert record.run_ids == [] or record.status == "failed"
    assert str(tmp_path) not in record.model_dump_json()


def test_missing_bundle_is_an_error_without_its_directory(tmp_path: Path) -> None:
    record = build_grc_record(tmp_path / "absent.zip")
    assert record.status == "error"
    assert record.bundle_sha256 is None
    assert str(tmp_path) not in record.model_dump_json()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
def test_fifo_does_not_block(tmp_path: Path) -> None:
    fifo = tmp_path / "pipe.zip"
    os.mkfifo(fifo)
    assert build_grc_record(fifo).status == "error"


def test_csv_matches_the_recorded_header_and_defuses_formulas() -> None:
    record = GrcVerificationRecord(
        evaluated_at=WHEN.isoformat(),
        bundle_file='=HYPERLINK("x").zip',
        status="error",
        declared_control_ids=["A;1", "B"],
    )
    text = render_grc_export([record], "csv")
    assert text.splitlines()[0] == RECORDED_HEADER
    assert ",".join(CSV_COLUMNS) == RECORDED_HEADER
    (row,) = list(csv.DictReader(io.StringIO(text)))
    assert row["bundle_file"].startswith("'=")
    assert json.loads(row["declared_control_ids"]) == ["A;1", "B"]
    assert row["bundle_sha256"] == ""
    assert row["members_signed"] == "false"


def test_json_export_round_trips(tmp_path: Path) -> None:
    record = GrcVerificationRecord(
        evaluated_at=WHEN.isoformat(), bundle_file="b.zip", status="failed"
    )
    out = write_grc_export([record], tmp_path / "out.json", "json")
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["schema_version"] == SCHEMA_VERSION
    assert [GrcVerificationRecord(**r) for r in document["records"]] == [record]


def test_export_never_overwrites(tmp_path: Path) -> None:
    out = tmp_path / "out.csv"
    out.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_grc_export([], out, "csv")
    assert out.read_text(encoding="utf-8") == "keep"


def test_unknown_format_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "out.xml"
    with pytest.raises(GrcExportError):
        write_grc_export([], out, "xml")  # type: ignore[arg-type]
    assert not out.exists()
