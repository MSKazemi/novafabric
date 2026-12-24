"""Capsules in the other mode's store are reported, never moved (decision A25).

Dashboard mode writes to ``/data/capsules``; server mode, with
``NOVAFABRIC_CAPSULE_DIR`` unset, to ``$NOVAFABRIC_HOME/capsules``. After a switch
the old capsules seemed to vanish. These tests pin the warning that names both
paths, its silence when there is nothing to report, and the bound on the scan.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from novafabric import _capsule_dir_mismatch as m
from novafabric.cli import _server_preflight as pf


def _capsule(store: Path, run_id: str = "run-0001") -> Path:
    run = store / run_id
    run.mkdir(parents=True)
    (run / m.CAPSULE_MANIFEST).write_text("run_id: " + run_id + "\n")
    return run


def _layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """The image layout: ``<root>/nova`` is the home, ``<root>/capsules`` beside it."""
    root = tmp_path / "data"
    home = root / "nova"
    home.mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return home, root / "capsules"


# ---------------------------------------------------------------------------
# candidate_capsule_dirs
# ---------------------------------------------------------------------------


def test_candidates_with_an_explicit_home_are_both_stores(tmp_path: Path) -> None:
    home = tmp_path / "nova"
    resolved = tmp_path / "elsewhere"
    got = m.candidate_capsule_dirs(resolved, home, home_is_explicit=True)
    assert got == [home / "capsules", tmp_path / "capsules"]


def test_candidates_without_an_explicit_home_skip_the_sibling(tmp_path: Path) -> None:
    home = tmp_path / ".novafabric"
    got = m.candidate_capsule_dirs(tmp_path / "x", home, home_is_explicit=False)
    assert got == [home / "capsules"]


def test_candidates_leave_out_the_resolved_store(tmp_path: Path) -> None:
    home = tmp_path / "nova"
    resolved = home / "capsules"
    got = m.candidate_capsule_dirs(resolved, home, home_is_explicit=True)
    assert got == [tmp_path / "capsules"]


def test_candidates_compare_normalised_paths(tmp_path: Path) -> None:
    home = tmp_path / "nova"
    resolved = home / ".." / "capsules"  # the sibling, spelt another way
    got = m.candidate_capsule_dirs(resolved, home, home_is_explicit=True)
    assert got == [home / "capsules"]


# ---------------------------------------------------------------------------
# first_capsule / find_capsule_dir_mismatch
# ---------------------------------------------------------------------------


def test_other_store_with_a_capsule_is_reported_naming_both_paths(tmp_path: Path) -> None:
    resolved = tmp_path / "nova" / "capsules"
    other = tmp_path / "capsules"
    run = _capsule(other)

    mismatch = m.find_capsule_dir_mismatch(resolved, [other])

    assert mismatch is not None
    assert mismatch.resolved == resolved
    assert mismatch.other == other
    assert mismatch.example == run
    text = mismatch.message()
    assert str(resolved) in text
    assert str(other) in text
    assert f"NOVAFABRIC_CAPSULE_DIR={other}" in text
    assert "Nothing was moved" in text


def test_absent_store_gives_no_warning(tmp_path: Path) -> None:
    assert m.find_capsule_dir_mismatch(tmp_path / "a", [tmp_path / "absent"]) is None


def test_empty_store_gives_no_warning(tmp_path: Path) -> None:
    other = tmp_path / "capsules"
    other.mkdir()
    assert m.find_capsule_dir_mismatch(tmp_path / "a", [other]) is None


def test_store_without_a_manifest_gives_no_warning(tmp_path: Path) -> None:
    other = tmp_path / "capsules"
    (other / "not-a-capsule").mkdir(parents=True)
    (other / "not-a-capsule" / "notes.txt").write_text("x")
    (other / "loose-file.yaml").write_text("x")
    assert m.find_capsule_dir_mismatch(tmp_path / "a", [other]) is None


def test_a_file_where_the_store_should_be_gives_no_warning(tmp_path: Path) -> None:
    other = tmp_path / "capsules"
    other.write_text("not a directory")
    assert m.first_capsule(other) is None


def test_symlinked_capsule_entry_is_not_followed(tmp_path: Path) -> None:
    real = _capsule(tmp_path / "real-store")
    other = tmp_path / "capsules"
    other.mkdir()
    (other / "linked").symlink_to(real, target_is_directory=True)
    assert m.first_capsule(other) is None


def test_zero_limit_scans_nothing(tmp_path: Path) -> None:
    other = tmp_path / "capsules"
    _capsule(other)
    assert m.first_capsule(other, limit=0) is None


class _CountingScandir:
    """An endless directory of non-capsule entries that counts what was read."""

    class _Entry:
        def __init__(self, n: int) -> None:
            self.name = f"entry-{n}"
            self.path = f"/nonexistent/{self.name}"

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return False

    def __init__(self) -> None:
        self.read = 0

    def __call__(self, _root: object) -> _CountingScandir:
        return self

    def __enter__(self) -> _CountingScandir:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def __iter__(self) -> Iterator[_CountingScandir._Entry]:
        while True:
            self.read += 1
            yield self._Entry(self.read)


def test_scan_stops_after_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _CountingScandir()
    monkeypatch.setattr(m.os, "scandir", fake)

    assert m.first_capsule(tmp_path, limit=7) is None
    assert fake.read == 7


def test_capsule_beyond_the_limit_is_not_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _CountingScandir()
    monkeypatch.setattr(m.os, "scandir", fake)

    assert m.find_capsule_dir_mismatch(tmp_path / "a", [tmp_path], limit=m.SCAN_LIMIT) is None
    assert fake.read == m.SCAN_LIMIT


# ---------------------------------------------------------------------------
# capsule_dir_mismatch_from_env: the two directions of the mode switch
# ---------------------------------------------------------------------------


def test_dashboard_capsules_are_reported_after_switching_to_server_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, dashboard_store = _layout(tmp_path, monkeypatch)
    _capsule(dashboard_store)

    mismatch = m.capsule_dir_mismatch_from_env()

    assert mismatch is not None
    assert mismatch.resolved == home / "capsules"
    assert mismatch.other == dashboard_store


def test_server_capsules_are_reported_when_the_env_points_at_the_dashboard_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, dashboard_store = _layout(tmp_path, monkeypatch)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(dashboard_store))
    _capsule(home / "capsules")

    mismatch = m.capsule_dir_mismatch_from_env()

    assert mismatch is not None
    assert mismatch.resolved == dashboard_store
    assert mismatch.other == home / "capsules"


def test_capsules_only_in_the_resolved_store_give_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, dashboard_store = _layout(tmp_path, monkeypatch)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(dashboard_store))
    _capsule(dashboard_store)

    assert m.capsule_dir_mismatch_from_env() is None


def test_default_home_never_looks_beside_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_HOME", raising=False)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    _capsule(tmp_path / "capsules")  # ~/capsules, beside ~/.novafabric

    assert m.capsule_dir_mismatch_from_env() is None


# ---------------------------------------------------------------------------
# server start-up warning
# ---------------------------------------------------------------------------


def test_startup_warning_is_logged_with_both_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    home, dashboard_store = _layout(tmp_path, monkeypatch)
    _capsule(dashboard_store)
    log = logging.getLogger("test.capsule_dir_mismatch")

    with caplog.at_level(logging.WARNING, logger=log.name):
        mismatch = m.warn_on_capsule_dir_mismatch(log)

    assert mismatch is not None
    records = [r for r in caplog.records if r.name == log.name]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    assert str(dashboard_store) in record.getMessage()
    assert str(home / "capsules") in record.getMessage()
    assert getattr(record, "event", None) == "capsule_dir_mismatch"
    assert getattr(record, "other_capsule_dir", None) == str(dashboard_store)


def test_startup_logs_nothing_when_there_is_no_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _layout(tmp_path, monkeypatch)
    log = logging.getLogger("test.capsule_dir_mismatch.quiet")

    with caplog.at_level(logging.WARNING, logger=log.name):
        assert m.warn_on_capsule_dir_mismatch(log) is None

    assert [r for r in caplog.records if r.name == log.name] == []


def test_startup_check_that_raises_does_not_break_startup(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(**_kw: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(m, "capsule_dir_mismatch_from_env", boom)
    log = logging.getLogger("test.capsule_dir_mismatch.boom")

    with caplog.at_level(logging.WARNING, logger=log.name):
        assert m.warn_on_capsule_dir_mismatch(log) is None

    assert [r for r in caplog.records if r.name == log.name] == []


# ---------------------------------------------------------------------------
# nova doctor --check-server: the capsule-store check
# ---------------------------------------------------------------------------


def test_doctor_check_warns_naming_both_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, dashboard_store = _layout(tmp_path, monkeypatch)
    _capsule(dashboard_store)

    result = pf.check_capsule_store()

    assert result.name == "capsule-store"
    assert result.status == "WARN"
    assert str(dashboard_store) in result.detail
    assert str(home / "capsules") in result.detail
    assert f"NOVAFABRIC_CAPSULE_DIR={dashboard_store}" in result.fix


def test_doctor_check_passes_with_no_other_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _ = _layout(tmp_path, monkeypatch)
    _capsule(home / "capsules")

    result = pf.check_capsule_store()

    assert result.status == "PASS"
    assert result.fix == ""
