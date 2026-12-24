"""The run index reads a run again when something appears at ``.seal``.

Its dates were kept by the stamp of ``capsule.yaml``, which a file or a dangling link at
``.seal`` does not change: the run went on being served from a copy nobody vouches for.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.query.cache import RunDateStore
from novafabric.query.indexer import manifest_stamp


@pytest.fixture
def run(tmp_path: Path) -> Path:
    capsule = tmp_path / "runs" / "r1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        "run_id: r1\ncreated_at: '2026-01-01T00:00:00Z'\nfinished_at: '2026-01-01T00:01:00Z'\n"
    )
    return capsule


def _dates(tmp_path: Path, *, restarted: bool, store: RunDateStore) -> object:
    reader = RunDateStore(tmp_path / "cache.db") if restarted else store
    return reader.of(tmp_path / "runs", ["r1"])["r1"]


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("kind", ["file", "dangling-link"])
def test_a_run_is_read_again(run: Path, tmp_path: Path, kind: str, restarted: bool) -> None:
    store = RunDateStore(tmp_path / "cache.db")
    assert _dates(tmp_path, restarted=False, store=store) is not None

    seal = run / ".seal"
    seal.write_text("x") if kind == "file" else seal.symlink_to(run / "nowhere")
    assert _dates(tmp_path, restarted=restarted, store=store) is None

    seal.unlink()
    assert _dates(tmp_path, restarted=restarted, store=store) is not None


def test_the_stamp_of_a_run_without_a_seal_is_its_manifest(run: Path) -> None:
    stamp = manifest_stamp(str(run))
    assert stamp is not None and stamp.name == "capsule.yaml"
    (run / ".seal").mkdir()  # empty: capsule.yaml is still what is read
    assert manifest_stamp(str(run)) == stamp


def test_a_seal_alone_is_a_capsule_to_look_at(run: Path) -> None:
    (run / "capsule.yaml").unlink()
    assert manifest_stamp(str(run)) is None
    (run / ".seal").write_text("x")
    assert manifest_stamp(str(run)) is not None
