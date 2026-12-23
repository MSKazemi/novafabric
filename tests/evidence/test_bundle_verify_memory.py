"""Verifying an Evidence Bundle does not hold the capsule copy in memory.

The tests count the bytes one read of a member returns, not time or memory.
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.bundle_verify import verify_bundle_archive
from novafabric.evidence.merkle import ROOT_VERSIONS, root_over_files, roots_over_streams
from novafabric.evidence.signing import LocalSigner, generate_keypair

CHUNK = 1 << 20
BIG = 4 * CHUNK


def test_streamed_roots_equal_the_roots_over_whole_files() -> None:
    files = {"b/c": b"x" * (CHUNK + 1), "a": b"", "b.txt": b"three"}
    streamed = roots_over_streams(
        (name, iter([data[:5], data[5:]])) for name, data in files.items()
    )
    assert streamed == {
        root_over_files(files.items(), version=version) for version in ROOT_VERSIONS
    }


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    capsule = (
        CaptureOrchestrator(base_dir=tmp_path / "runs")
        .run(command=[sys.executable, "-c", "print('hi')"])
        .capsule_dir
    )
    (capsule / "outputs").mkdir(exist_ok=True)
    (capsule / "outputs" / "big.bin").write_bytes(b"z" * BIG)
    private, _public = generate_keypair(tmp_path / "keys")
    return EvidenceBundleBuilder(capsule, LocalSigner(private), tmp_path / "b.zip").build()


def test_verify_reads_a_large_capsule_file_in_pieces(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    largest = {"read": 0, "total": 0}
    read = zipfile.ZipExtFile.read

    def counted(self: Any, n: int = -1) -> bytes:
        data = read(self, n)
        if self.name == "run-capsule/outputs/big.bin":
            largest["read"] = max(largest["read"], len(data))
            largest["total"] += len(data)
        return data

    monkeypatch.setattr(zipfile.ZipExtFile, "read", counted)
    with zipfile.ZipFile(bundle) as zf:
        outcome = verify_bundle_archive(zf)
    assert outcome.signed_content_ok, json.dumps(outcome.problems())
    assert largest["total"] >= BIG  # it was checked
    assert largest["read"] <= CHUNK
