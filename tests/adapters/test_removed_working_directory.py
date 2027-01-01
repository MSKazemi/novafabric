"""An adapter call survives a working directory that was removed under the process."""
from __future__ import annotations

from pathlib import Path

import pytest

from novafabric._paths import adapter_default_runs_dir
from novafabric.adapters._capsule import ReplayedRun, UncapturedRun, begin_capture


def _remove_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()


def test_a_call_with_no_usable_default_store_runs_uncaptured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    _remove_working_directory(tmp_path, monkeypatch)

    cap = begin_capture(framework="dspy", run_name="r", data_dir=None)

    assert isinstance(cap, UncapturedRun)
    assert not isinstance(cap, ReplayedRun)


def test_the_store_under_the_nova_home_does_not_need_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    _remove_working_directory(tmp_path, monkeypatch)

    assert adapter_default_runs_dir() == tmp_path / "home" / "runs"
