"""An existing PII table that cannot be read is an error, not an empty table."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("pyarrow")

from novafabric.evidence_fabric.pii_table import (  # noqa: E402
    LocalPIITable,
    PIIEvent,
    PIITableUnreadableError,
)

EVENT = PIIEvent(
    run_id="r1", tenant="t", detector="d", pii_type="email", redacted=True, pepper_hash="h"
)


def _damaged(tmp_path: Path) -> tuple[LocalPIITable, Path, bytes]:
    table = LocalPIITable(tmp_path)
    table.append(EVENT)
    path = tmp_path / "pii_events.parquet"
    damaged = path.read_bytes()[:-8]
    path.write_bytes(damaged)
    return table, path, damaged


def test_append_keeps_an_unreadable_file(tmp_path: Path) -> None:
    table, path, damaged = _damaged(tmp_path)

    with pytest.raises(PIITableUnreadableError, match="pii_events.parquet"):
        table.append(EVENT)

    assert path.read_bytes() == damaged


def test_query_and_export_do_not_report_an_empty_table(tmp_path: Path) -> None:
    table, _, _ = _damaged(tmp_path)
    now = datetime.now(timezone.utc)

    with pytest.raises(PIITableUnreadableError):
        table.query("t", now - timedelta(days=1), now)
    with pytest.raises(PIITableUnreadableError):
        table.export_parquet(tmp_path / "out.parquet")

    assert not (tmp_path / "out.parquet").exists()


def test_a_failed_write_leaves_the_previous_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pyarrow.parquet as pq

    table = LocalPIITable(tmp_path)
    table.append(EVENT)
    path = tmp_path / "pii_events.parquet"
    before = path.read_bytes()

    def full_disk(_table: object, where: str, **_kwargs: object) -> None:
        Path(where).write_bytes(b"PAR1 partial")
        raise OSError("No space left on device")

    monkeypatch.setattr(pq, "write_table", full_disk)
    with pytest.raises(OSError, match="No space left"):
        table.append(EVENT)

    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["metadata", "pii_events.parquet"]
