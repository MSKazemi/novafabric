"""An export manifest is refused on how much it would parse into, and says so briefly."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.import_blob import service
from novafabric.import_blob.service import EXIT_INVALID, ImportOutcome, import_batch


def _import(tmp_path: Path, manifest: bytes) -> ImportOutcome:
    source = tmp_path / "source"
    source.mkdir()
    (source / "export-manifest.json").write_bytes(manifest)
    return import_batch(
        source, capsule_root=tmp_path / "store", allow_unsigned=True,
        receipts_dir=tmp_path / "receipts", audit_log_path=tmp_path / "audit.jsonl",
        db_path=tmp_path / "registry.db",
    )


def test_a_manifest_of_too_many_values_is_refused_unparsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_MANIFEST_VALUES", 100)
    outcome = _import(tmp_path, b"[" + b"[]," * 100 + b"[]]")
    assert outcome.exit_code == EXIT_INVALID
    assert "more than 100 JSON values" in outcome.receipt.verification.problems[0]


def test_schema_problems_are_listed_up_to_a_limit(tmp_path: Path) -> None:
    outcome = _import(tmp_path, b'{"members":[' + b"[]," * 500 + b"[]]}")
    problems = outcome.receipt.verification.problems
    assert outcome.exit_code == EXIT_INVALID
    assert len(problems) == service.MAX_SCHEMA_PROBLEMS + 1
    assert problems[-1] == "more schema violations are not listed"
    assert all(len(p) < 1000 for p in problems)
