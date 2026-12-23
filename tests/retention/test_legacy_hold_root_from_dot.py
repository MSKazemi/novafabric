"""The legacy hold roots beside the store are found however the store path is written."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.retention.holds import capsule_base_holds_roots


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
    (real / "capsules" / "other").mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (work / "link").symlink_to(real / "capsules" / "other")
    (work / "in").symlink_to(real / "capsules" / "inner")
    monkeypatch.chdir(work)

    assert real.resolve() / "registries" in capsule_base_holds_roots(Path(written))
