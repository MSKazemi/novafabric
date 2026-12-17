"""The capture spool sink's operator-set byte bound (``NOVAFABRIC_SPOOL_MAX_MB``).

Before a write that would take the committed segments over the bound, the sink
evicts acknowledged segments oldest-first; if only unforwarded segments remain it
drops the new event, counts it and logs it (rate-limited). It never evicts an
unforwarded segment and never raises into the workload.

Planted segments are sparse files (``truncate``), so a 16 MiB spool costs no disk.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from novafabric.capture.spool_sink import (
    DEFAULT_SPOOL_MAX_MB,
    SPOOL_MAX_MB_ENV,
    SpoolSink,
    SpoolSizeConfigError,
)

_MIB = 1024 * 1024
_LOGGER = "novafabric.capture.spool_sink"


@pytest.fixture(autouse=True)
def _no_spool_bound_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SPOOL_MAX_MB_ENV, raising=False)


def _plant(spool: Path, seq: int, size: int) -> Path:
    """A committed segment of *size* bytes (sparse) at sequence *seq*."""
    spool.mkdir(parents=True, exist_ok=True)
    path = spool / f"{seq:020d}.jsonl"
    with open(path, "wb") as fh:
        fh.truncate(size)
    return path


def _ack(spool: Path, seq: int) -> None:
    (spool / "checkpoint.json").write_text(json.dumps({"last_ack_seq": seq, "byte_offset": 0}))


def _segments(spool: Path) -> list[str]:
    return sorted(p.name for p in spool.glob("*.jsonl"))


def _emit(sink: SpoolSink) -> None:
    sink.emit_event(event_type="RunStarted", run_id="r", agent_id="a")


def _full_drop_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and getattr(r, "reason", None) == "spool_full_bytes"
    ]


# ------------------------------------------------------------ under the bound


def test_under_the_bound_every_event_is_written(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    sink = SpoolSink(spool, max_mb=16)
    for _ in range(3):
        _emit(sink)

    assert len(_segments(spool)) == 3
    assert sink.dropped == 0
    assert sink.evicted == 0
    on_disk = sum(p.stat().st_size for p in spool.glob("*.jsonl"))
    assert sink.spool_bytes == on_disk


# ------------------------------------------------------------ the startup scan


def test_the_startup_scan_initialises_the_running_total(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    _plant(spool, 1, 1000)
    _plant(spool, 2, 2500)
    # Not committed segments: never counted.
    (spool / "00000000000000000003.123.jsonl.tmp").write_bytes(b"x" * 4000)
    (spool / "notaseq.jsonl").write_bytes(b"x" * 4000)
    _ack(spool, 1)

    sink = SpoolSink(spool, max_mb=16)

    assert sink.spool_bytes == 3500


def test_a_missing_spool_directory_starts_at_zero(tmp_path: Path) -> None:
    sink = SpoolSink(tmp_path / "fresh", max_mb=16)
    assert sink.spool_bytes == 0


# ------------------------------------------------------------ over the bound


def test_over_the_bound_acked_segments_are_evicted_oldest_first(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    planted = [_plant(spool, seq, 4 * _MIB) for seq in (1, 2, 3, 4)]  # exactly 16 MiB
    _ack(spool, 3)
    sink = SpoolSink(spool, max_mb=16)

    _emit(sink)

    # One eviction frees room down to the low-water mark; seg 1 is the oldest.
    assert not planted[0].exists()
    assert all(p.exists() for p in planted[1:])
    assert len(_segments(spool)) == 4  # segs 2-4 plus the new event
    assert sink.evicted == 1
    assert sink.dropped == 0
    assert sink.spool_bytes <= sink.max_bytes


def test_eviction_never_passes_the_first_unacked_segment(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    planted = [_plant(spool, seq, 8 * _MIB) for seq in (1, 2)]  # 16 MiB
    _ack(spool, 1)
    # A large unforwarded segment after the acked one keeps the spool over the bound.
    big = _plant(spool, 3, 9 * _MIB)
    sink = SpoolSink(spool, max_mb=16)

    _emit(sink)

    assert not planted[0].exists()  # acked: evicted
    assert planted[1].exists() and big.exists()  # unforwarded: kept
    assert sink.evicted == 1
    assert sink.dropped == 1  # 17 MiB of unforwarded events still over the bound


@pytest.mark.parametrize(
    "checkpoint",
    [None, {"last_ack_seq": 0}, {"last_ack_seq": 2**64 - 1}, "not json"],
    ids=["no-checkpoint", "acked-below-all", "never-acked-sentinel", "malformed"],
)
def test_with_only_unacked_segments_the_event_is_dropped_visibly(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, checkpoint: object
) -> None:
    spool = tmp_path / "spool"
    planted = [_plant(spool, seq, 4 * _MIB) for seq in (1, 2, 3, 4)]
    if checkpoint is not None:
        text = checkpoint if isinstance(checkpoint, str) else json.dumps(checkpoint)
        (spool / "checkpoint.json").write_text(text)
    sink = SpoolSink(spool, max_mb=16)

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        _emit(sink)  # never raises

    assert all(p.exists() for p in planted)  # nothing unforwarded is evicted
    assert len(_segments(spool)) == 4  # the new event was not written
    assert sink.dropped == 1
    assert sink.evicted == 0
    (warning,) = _full_drop_warnings(caplog)
    assert getattr(warning, "nova_event", None) == "capture.record_dropped"
    assert getattr(warning, "stream", None) == "spool"
    assert getattr(warning, "max_bytes", None) == 16 * _MIB


def test_the_full_spool_warning_is_rate_limited_but_every_drop_is_counted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    spool = tmp_path / "spool"
    for seq in (1, 2, 3, 4):
        _plant(spool, seq, 4 * _MIB)
    sink = SpoolSink(spool, max_mb=16)

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        for _ in range(5):
            _emit(sink)

    assert sink.dropped == 5
    assert len(_full_drop_warnings(caplog)) == 1
    debug = [
        r
        for r in caplog.records
        if r.levelno == logging.DEBUG and getattr(r, "reason", None) == "spool_full_bytes"
    ]
    assert len(debug) == 4


def test_a_full_drop_is_counted_on_the_active_recorder(tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    for seq in (1, 2, 3, 4):
        _plant(spool, seq, 4 * _MIB)
    sink = SpoolSink(spool, max_mb=16)
    recorder = MagicMock()

    with patch("novafabric.capture.spool_sink.get_current_recorder", return_value=recorder):
        _emit(sink)

    recorder.note_drop.assert_called_once_with("spool")


def test_a_stale_running_total_is_corrected_before_dropping(tmp_path: Path) -> None:
    """The forwarder deletes acked segments itself; the sink must not drop on stale bytes."""
    spool = tmp_path / "spool"
    planted = [_plant(spool, seq, 4 * _MIB) for seq in (1, 2, 3, 4)]
    sink = SpoolSink(spool, max_mb=16)
    assert sink.spool_bytes == 16 * _MIB
    for path in planted:  # the forwarder reclaims them after acking
        path.unlink()

    _emit(sink)

    assert sink.dropped == 0
    assert len(_segments(spool)) == 1
    assert sink.spool_bytes < _MIB


# ------------------------------------------------------------ configuration


def test_the_default_bound_is_256_mib(tmp_path: Path) -> None:
    sink = SpoolSink(tmp_path / "spool")
    assert DEFAULT_SPOOL_MAX_MB == 256
    assert sink.max_bytes == 256 * _MIB


def test_the_env_var_sets_the_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SPOOL_MAX_MB_ENV, "32")
    assert SpoolSink(tmp_path / "spool").max_bytes == 32 * _MIB


def test_an_empty_env_var_means_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SPOOL_MAX_MB_ENV, "  ")
    assert SpoolSink(tmp_path / "spool").max_bytes == DEFAULT_SPOOL_MAX_MB * _MIB


def test_the_argument_overrides_the_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SPOOL_MAX_MB_ENV, "32")
    assert SpoolSink(tmp_path / "spool", max_mb=64).max_bytes == 64 * _MIB


@pytest.mark.parametrize("value", ["abc", "-5", "0", "15", "1.5", "16MB", "0x20", "١٦"])
def test_an_invalid_env_value_is_a_named_error_at_construction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    value: str,
) -> None:
    monkeypatch.setenv(SPOOL_MAX_MB_ENV, value)
    spool = tmp_path / "spool"

    with caplog.at_level(logging.WARNING, logger=_LOGGER), pytest.raises(SpoolSizeConfigError):
        SpoolSink(spool)

    assert not spool.exists()  # refused before the spool directory is touched
    assert any(
        getattr(r, "nova_event", None) == "capture.spool_config_invalid" for r in caplog.records
    )


@pytest.mark.parametrize("value", [0, 15, -1, True])
def test_an_invalid_argument_is_a_named_error(tmp_path: Path, value: int) -> None:
    with pytest.raises(SpoolSizeConfigError):
        SpoolSink(tmp_path / "spool", max_mb=value)


def test_the_config_error_is_a_value_error() -> None:
    assert issubclass(SpoolSizeConfigError, ValueError)


def test_segments_the_forwarder_set_aside_count_toward_the_bound(tmp_path: Path) -> None:
    """They hold unsent events and are never deleted, so the bound must see them."""
    spool = tmp_path / "spool"
    spool.mkdir()
    aside = spool / "00000000000000000001.jsonl.1765768800000000000.unreadable"
    with open(aside, "wb") as fh:
        fh.truncate(16 * _MIB)

    sink = SpoolSink(spool, max_mb=16)
    assert sink.spool_bytes == 16 * _MIB
    _emit(sink)

    assert sink.dropped == 1
    assert _segments(spool) == []
    assert aside.exists()
