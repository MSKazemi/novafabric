"""The legacy hold root beside the store is found however the store path is written."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.retention.holds import capsule_base_holds_root


@pytest.mark.parametrize("written", [".", "sub/.."])
def test_the_root_beside_the_store_is_found_from_inside_it(
    written: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "capsules"
    (store / "sub").mkdir(parents=True)
    monkeypatch.chdir(store)

    assert capsule_base_holds_root(Path(written)) == Path.cwd().parent / "registries"
