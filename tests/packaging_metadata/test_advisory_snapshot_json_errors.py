"""``load_snapshot`` refuses every unreadable snapshot with its named error (ADR-0249 D4).

It caught only ``JSONDecodeError`` and ``UnicodeDecodeError``, so two inputs within the
size limit escaped as raw exceptions and ``nova doctor --check-cves`` crashed with a
traceback instead of its FAIL line: a deeply nested document (``RecursionError``) and an
integer literal longer than Python's digit limit (a plain ``ValueError``). It also read
the whole file before truncating, so a file that grew after the size check was read
into memory in full.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from novafabric.export_blob.advisory_snapshot import (
    SCHEMA,
    AdvisorySnapshotError,
    load_snapshot,
)


def _doc() -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "source": "osv.dev",
        "ecosystem": "PyPI",
        "snapshot_at": "2026-12-01T10:00:00Z",
        "packages": [],
    }


def test_a_valid_snapshot_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    path.write_text(json.dumps(_doc()), encoding="utf-8")
    assert load_snapshot(path).packages == []


def test_a_deeply_nested_document_is_a_named_error(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    path.write_text("[" * 200_000, encoding="utf-8")
    with pytest.raises(AdvisorySnapshotError, match="nested too deeply"):
        load_snapshot(path)


def test_an_integer_past_the_digit_limit_is_a_named_error(tmp_path: Path) -> None:
    limit = sys.get_int_max_str_digits()
    if limit == 0:
        pytest.skip("integer digit limit disabled in this interpreter")
    head = json.dumps(_doc())[:-1]
    path = tmp_path / "s.json"
    path.write_text(f'{head}, "padding": {"9" * (limit + 1)}}}', encoding="utf-8")
    with pytest.raises(AdvisorySnapshotError, match="not valid JSON"):
        load_snapshot(path)


class _GrownPath(type(Path())):  # type: ignore[misc]
    """A path whose stat() reports a tiny file, as if it grew after the size check."""

    reads: list[int] = []

    def stat(self, *args: Any, **kwargs: Any) -> os.stat_result:
        real = super().stat(*args, **kwargs)
        fields = list(real)
        fields[6] = 1  # st_size
        return os.stat_result(fields)

    def open(self, *args: Any, **kwargs: Any) -> Any:  # noqa: A003
        handle = super().open(*args, **kwargs)
        reads = self.reads

        class _Recorder:
            def __enter__(self) -> _Recorder:
                return self

            def __exit__(self, *exc: object) -> None:
                handle.close()

            def read(self, n: int = -1) -> bytes:
                reads.append(n)
                return handle.read(n)

        return _Recorder()


def test_a_file_that_grew_after_the_size_check_is_not_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.export_blob.advisory_snapshot.MAX_SNAPSHOT_BYTES", 100)
    (tmp_path / "s.json").write_bytes(b" " * 10_000)
    path = _GrownPath(tmp_path / "s.json")
    _GrownPath.reads = []

    with pytest.raises(AdvisorySnapshotError, match="larger than"):
        load_snapshot(path)

    assert _GrownPath.reads == [101]  # never an unbounded read(-1)
