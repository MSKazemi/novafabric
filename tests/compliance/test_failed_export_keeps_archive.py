"""A failed export leaves the archive that was already there, and no partial one."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from novafabric.compliance.export.examiner import BagItExporter
from novafabric.compliance.export.ro_crate import RoCrateTooLargeError, export_ro_crate


@pytest.fixture()
def capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "run-a"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        "run_id: run-a\ncapsule_id: run-a\ncreated_at: '2026-07-01T00:00:00Z'\n"
    )
    (capsule / "outputs" / "o.txt").write_text("x" * 5000)
    return capsule


def test_a_failed_crate_export_keeps_the_earlier_crate(capsule: Path, tmp_path: Path) -> None:
    crate = tmp_path / "out" / "crate.zip"
    export_ro_crate(capsule, crate, allow_unsafe_skips=True)
    earlier = crate.read_bytes()

    with pytest.raises(RoCrateTooLargeError):
        export_ro_crate(capsule, crate, allow_unsafe_skips=True, max_bytes=100)

    assert crate.read_bytes() == earlier
    assert [p.name for p in crate.parent.iterdir()] == ["crate.zip"]


def test_a_failed_bag_export_keeps_the_earlier_bag(capsule: Path, tmp_path: Path) -> None:
    exporter = BagItExporter("run-a", capsule)
    bag = exporter.export(tmp_path / "bags", allow_unsafe_skips=True)
    earlier = bag.read_bytes()

    with mock.patch("shutil.copyfileobj", side_effect=OSError(28, "disk full")):
        with pytest.raises(OSError, match="disk full"):
            exporter.export(tmp_path / "bags", allow_unsafe_skips=True)

    assert bag.read_bytes() == earlier
    assert [p.name for p in bag.parent.iterdir()] == [bag.name]
