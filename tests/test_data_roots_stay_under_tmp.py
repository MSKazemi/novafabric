"""A test that resolves a data root outside the test tmp area is reported.

``tests/conftest.py`` points ``NOVAFABRIC_HOME`` and ``NOVA_DATA_DIR`` at tmp for every
test and strips ``NOVAFABRIC_CAPSULE_DIR``; ``_data_roots_stay_under_tmp`` then fails any
test that leaves one of the roots elsewhere. These tests pin the environment it gives, and
the check it applies.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from _data_roots import stray_data_roots

from novafabric._paths import default_capsule_dir, nova_home


def test_every_data_root_starts_under_the_test_tmp(tmp_path_factory: pytest.TempPathFactory) -> None:
    allowed = [tmp_path_factory.getbasetemp().resolve(), Path(tempfile.gettempdir()).resolve()]

    assert stray_data_roots(allowed) == []
    assert nova_home().is_relative_to(tmp_path_factory.getbasetemp().resolve())
    assert default_capsule_dir().parent == nova_home()


def test_the_guard_is_applied_to_every_test(request: pytest.FixtureRequest) -> None:
    assert "_data_roots_stay_under_tmp" in request.fixturenames


@pytest.mark.parametrize("name", ["NOVAFABRIC_HOME", "NOVAFABRIC_CAPSULE_DIR", "NOVA_DATA_DIR"])
def test_a_root_outside_tmp_is_reported(
    name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live = Path.home() / "live-data-that-must-not-be-touched"
    monkeypatch.setenv(name, str(live))
    reported = stray_data_roots([tmp_path.resolve()])

    assert reported, f"{name} outside tmp was not reported"
    assert all(str(live) in line or "default_capsule_dir" in line for line in reported)
    monkeypatch.undo()


def test_removing_the_home_override_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("NOVAFABRIC_HOME")
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)

    reported = stray_data_roots([tmp_path.resolve()])

    assert any(line.startswith("nova_home()") for line in reported), reported
    monkeypatch.undo()
