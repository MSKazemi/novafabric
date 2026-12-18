"""A manifest that holds one object twice reads back from the files the writers produce.

The capture writer copies containers on the way to disk; the replay writer serialises the
mapping as given, so it emits a YAML alias. Both must load with the shared limits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.cli.insurance import _read_manifest
from novafabric.replay._replay_capsule import _write_manifest

RUN_ID = "01HZZZTESTREPEATEDOBJECT000"
SHARED = ["alpha", "beta"]


def _manifest() -> dict[str, Any]:
    shared = list(SHARED)
    return {
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "metadata": {"first": shared, "second": shared},
    }


def test_captured_capsule_reads_back(tmp_path: Path) -> None:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path / "caps")
    writer.open()

    finalize_in_process_capsule(writer.capsule_dir, _manifest(), run_id=RUN_ID, writer=writer)

    assert _read_manifest(writer.capsule_dir)["metadata"] == {"first": SHARED, "second": SHARED}


def test_a_manifest_written_with_an_alias_reads_back(tmp_path: Path) -> None:
    path = _write_manifest(tmp_path / "replayed", _manifest())

    text = path.read_text(encoding="utf-8")
    assert "*id" in text  # the premise: the writer really used an alias
    assert _bounded_yaml.safe_load(text)["metadata"] == {"first": SHARED, "second": SHARED}
    assert _read_manifest(path.parent)["metadata"] == {"first": SHARED, "second": SHARED}
