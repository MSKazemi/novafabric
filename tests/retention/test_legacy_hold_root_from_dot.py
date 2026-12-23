"""The legacy hold roots beside the store are found however the store path is written."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.backup.restore import _active_hold_ids
from novafabric.retention.holds import active_hold_ids, capsule_base_holds_roots


@pytest.mark.parametrize("written", [".", "sub/.."])
def test_the_root_beside_the_store_is_found_from_inside_it(
    written: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "capsules"
    (store / "sub").mkdir(parents=True)
    monkeypatch.chdir(store)

    roots = capsule_base_holds_roots(Path(written))

    assert Path.cwd().parent / "registries" in roots
    # Where the same spelling put a hold before: it must still be searched.
    assert Path(written).parent / "registries" in roots


@pytest.mark.parametrize("written", ["link/../capsules", "in/.."])
def test_a_link_before_dot_dot_is_searched_where_the_filesystem_goes(
    written: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real"
    (real / "capsules" / "inner").mkdir(parents=True)
    (real / "other").mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (work / "link").symlink_to(real / "other")
    (work / "in").symlink_to(real / "capsules" / "inner")
    monkeypatch.chdir(work)

    assert real.resolve() / "registries" in capsule_base_holds_roots(Path(written))


def _hold(root: Path, hold_id: str) -> None:
    (root / "reg").mkdir(parents=True)
    record = {"hold_id": hold_id, "registry": "reg", "released_at": None}
    (root / "reg" / "holds.jsonl").write_text(json.dumps(record) + "\n")


def test_a_store_link_whose_storage_is_away_counts_as_held(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "srv").mkdir()
    store = tmp_path / "srv" / "capsules"
    store.symlink_to(tmp_path / "away" / "capsules")

    assert active_hold_ids(extra_roots=capsule_base_holds_roots(store))
    assert active_hold_ids("reg", extra_roots=capsule_base_holds_roots(store))


def test_a_hold_written_with_the_store_as_dot_is_found_by_its_full_path(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    store = tmp_path / "data" / "capsules"
    _hold(store / "registries", "hold-dot")

    assert active_hold_ids(extra_roots=capsule_base_holds_roots(store)) == ["hold-dot"]


def test_restore_honours_a_hold_beside_a_store_outside_the_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "data" / "capsules"))
    _hold(tmp_path / "data" / "registries", "hold-deployed")
    _hold(tmp_path / "other" / "registries", "hold-target")

    assert _active_hold_ids(home) == ["hold-deployed"]
    assert sorted(_active_hold_ids(home, tmp_path / "other" / "capsules")) == [
        "hold-deployed",
        "hold-target",
    ]


def test_a_registry_is_read_when_is_dir_cannot_tell(tmp_path, monkeypatch):
    """Python 3.14 answers False from ``is_dir`` for an entry it cannot examine."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    _hold(tmp_path / "home" / "registries", "hold-home")
    real_is_dir = Path.is_dir
    monkeypatch.setattr(
        Path, "is_dir", lambda self: self.name != "reg" and real_is_dir(self)
    )

    assert active_hold_ids() == ["hold-home"]
