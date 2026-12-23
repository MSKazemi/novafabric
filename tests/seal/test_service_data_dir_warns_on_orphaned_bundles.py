"""The server and the dashboard warn once about seal bundles only under ``~/.novafabric``.

They used ``nova_home()`` for the promote bundle store; they now write to the directory ``nova
seal`` uses and still read the old one. While it holds a bundle that has not been copied, the
service logs one warning naming both places. The warning reads and moves nothing.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pytest

from novafabric import _paths
from novafabric.promote import service_data_dir
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.service_data_dir import service_seal_data_dir
from novafabric.promote.state_migration import uncopied_capsules

LOGGER = "novafabric.promote.service_data_dir"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.delenv("NOVAFABRIC_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    return user


def _old(home: Path) -> Path:
    return home / ".novafabric"


def _new(home: Path) -> Path:
    return home / ".local" / "share" / "novafabric"


def _put_proposal(base: Path) -> None:
    PromoteBundleStore(base).put_proposal("cap-1", b"envelope")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == LOGGER]


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_bundles_under_the_old_directory_warn_once_naming_both_paths(
    home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _put_proposal(_old(home))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert service_seal_data_dir() == _new(home)
        assert service_seal_data_dir() == _new(home)
    (message,) = _warnings(caplog)
    assert str(_old(home)) in message
    assert str(_new(home)) in message
    assert "nova seal migrate-bundles" in message


@pytest.mark.parametrize("kind", ["proposal", "approval", "bypass"])
def test_each_kind_of_stored_bundle_counts(
    home: Path, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    folder = _old(home) / "promote" / "cap-1" / kind
    folder.mkdir(parents=True)
    (folder / "b.json").write_text("{}")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        service_seal_data_dir()
    assert len(_warnings(caplog)) == 1


@pytest.mark.parametrize(
    "layout",
    ["absent", "empty-promote", "empty-capsule-dir", "not-a-bundle-file", "unknown-kind"],
)
def test_no_warning_when_the_old_directory_holds_no_bundle(
    home: Path, caplog: pytest.LogCaptureFixture, layout: str
) -> None:
    promote = _old(home) / "promote"
    if layout == "empty-promote":
        promote.mkdir(parents=True)
    elif layout == "empty-capsule-dir":
        (promote / "cap-1" / "proposal").mkdir(parents=True)
    elif layout == "not-a-bundle-file":
        (promote / "cap-1" / "proposal").mkdir(parents=True)
        (promote / "cap-1" / "proposal" / "notes.txt").write_text("x")
    elif layout == "unknown-kind":
        (promote / "cap-1" / "other").mkdir(parents=True)
        (promote / "cap-1" / "other" / "b.json").write_text("{}")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert service_seal_data_dir() == _new(home)
    assert _warnings(caplog) == []


def test_no_warning_when_novafabric_home_is_set(
    home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put_proposal(_old(home))
    chosen = tmp_path / "chosen"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(chosen))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert service_seal_data_dir() == chosen
    assert _warnings(caplog) == []


def test_no_warning_when_both_resolve_to_the_same_directory(
    home: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put_proposal(_old(home))
    monkeypatch.setattr(_paths, "seal_data_dir", _paths.nova_home)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert service_seal_data_dir() == _old(home)
    assert _warnings(caplog) == []


def test_the_warning_moves_nothing(
    home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _put_proposal(_old(home))
    before = _snapshot(_old(home))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        service_seal_data_dir()
    assert _snapshot(_old(home)) == before
    assert not _new(home).exists()


def test_a_linked_capsule_directory_is_not_followed(
    home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    elsewhere = tmp_path / "elsewhere" / "proposal"
    elsewhere.mkdir(parents=True)
    (elsewhere / "b.json").write_text("{}")
    promote = _old(home) / "promote"
    promote.mkdir(parents=True)
    (promote / "cap-1").symlink_to(elsewhere.parent, target_is_directory=True)
    assert uncopied_capsules(_new(home), _old(home)) == []
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        service_seal_data_dir()
    assert _warnings(caplog) == []


def test_a_store_that_cannot_be_listed_is_not_a_store(tmp_path: Path) -> None:
    assert uncopied_capsules(tmp_path / "new", tmp_path / "missing") == []
    (tmp_path / "file").write_text("x")
    assert uncopied_capsules(tmp_path / "new", tmp_path / "file") == []


def test_no_warning_once_the_old_bundles_are_copied(
    home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _put_proposal(_old(home))
    shutil.copytree(_old(home) / "promote", _new(home) / "promote")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        service_seal_data_dir()
    assert _warnings(caplog) == []


# The latch is module state: a test that leaves it set must not decide the next test's result.
# ``tests/conftest.py`` resets it around every test. These two share a worker (``xdist_group``)
# and run in file order, so the second fails if the latch leaked from the first.


@pytest.mark.xdist_group("service-data-dir-latch")
def test_a_test_may_leave_the_latch_set(home: Path, caplog: pytest.LogCaptureFixture) -> None:
    _put_proposal(_old(home))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        service_seal_data_dir()
    assert len(_warnings(caplog)) == 1
    assert service_data_dir._warned is True  # left set on purpose


@pytest.mark.xdist_group("service-data-dir-latch")
def test_the_next_test_still_sees_its_one_warning(
    home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert service_data_dir._warned is False
    _put_proposal(_old(home))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        service_seal_data_dir()
        service_seal_data_dir()
    assert len(_warnings(caplog)) == 1
