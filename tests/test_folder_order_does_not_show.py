"""What a command prints or picks must not depend on the order a disk lists a folder in.

The file system decides that order, so each check runs twice: with the entries listed by
name, and the other way round.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import patch

from typer.testing import CliRunner

from novafabric import _capsule_dir_mismatch
from novafabric.capsule.orphan import OrphanManager
from novafabric.capsule.tree_assembler import CapsuleTreeAssembler
from novafabric.cli.main import app
from novafabric.retention.holds import HOLDS_FILENAME, HoldLocations
from novafabric.serve import csp
from novafabric.serve.topology.snapshot_store_3d import SnapshotStore3D
from novafabric.support_bundle._collect import collect_recent_logs


def _same_both_ways(look: Callable[[], Any]) -> Any:
    listdir, scandir, iterdir = os.listdir, os.scandir, Path.iterdir
    seen = []
    for last_first in (False, True):

        def names(path: Any = ".", back: bool = last_first) -> list[str]:
            return sorted(listdir(path), reverse=back)

        def entries(path: Any = ".", back: bool = last_first) -> Any:
            with scandir(path) as found:
                return _Entries(sorted(found, key=lambda e: e.name, reverse=back))

        def children(self: Path, back: bool = last_first) -> Any:
            return iter(sorted(iterdir(self), reverse=back))

        with (
            patch.object(os, "listdir", names),
            patch.object(os, "scandir", entries),
            patch.object(Path, "iterdir", children),
        ):
            seen.append(look())
    assert seen[0] == seen[1]
    return seen[0]


class _Entries(nullcontext):  # type: ignore[type-arg]
    """An iterator that can be used as a context manager, as ``os.scandir`` returns."""

    def __init__(self, items: list[Any]) -> None:
        super().__init__(self)
        self._items = iter(items)

    def __iter__(self) -> _Entries:
        return self

    def __next__(self) -> Any:
        return next(self._items)

    def close(self) -> None:
        """Nothing is open."""


#: Parents that never arrived; the run id form is checked before a placeholder is made.
_GONE_1, _GONE_2 = "01MAKW83DDNMTHA6MAPMSVC6V1", "01MAKW83DDNMTHA6MAPMSVC6V2"


def _runs(spool: Path) -> None:
    for run_id, parent in (("a", _GONE_2), ("b", _GONE_1), ("c", _GONE_1)):
        (spool / run_id).mkdir(parents=True)
        (spool / run_id / "capsule.json").write_text(
            json.dumps(
                {"run_id": run_id, "parent_run_id": parent, "created_at": "2020-01-01T00:00:00Z"}
            )
        )
        (spool / run_id / "lineage.jsonl").write_text(
            json.dumps({"source_run_id": "root", "target_run_id": run_id}) + "\n"
        )


def test_the_children_of_a_run(tmp_path: Path) -> None:
    _runs(tmp_path)
    tree = _same_both_ways(
        lambda: [
            node.run_id
            for node in CapsuleTreeAssembler(tmp_path).assemble_tree(_GONE_1).root.children
        ]
    )
    assert tree == ["b", "c"]


def test_the_lineage_edges_of_a_run(tmp_path: Path) -> None:
    _runs(tmp_path)
    args = ["run", "lineage", "root", "--spool-dir", str(tmp_path), "--output", "json"]
    printed = _same_both_ways(lambda: CliRunner().invoke(app, args).output)
    assert [e["target_run_id"] for e in json.loads(printed)] == ["a", "b", "c"]


def test_the_placeholders_made_for_lost_parents(tmp_path: Path) -> None:
    for name in ("one", "two"):
        _runs(tmp_path / name)
    spools = iter(("one", "two"))
    made = _same_both_ways(lambda: OrphanManager(tmp_path / next(spools)).check_orphan_timeouts())
    assert made[:2] == [_GONE_2, _GONE_1]


def test_the_capsule_a_warning_names(tmp_path: Path) -> None:
    for run_id in ("run-1", "run-2"):
        (tmp_path / run_id).mkdir()
        (tmp_path / run_id / "capsule.yaml").write_text("run_id: x\n")
    found = _same_both_ways(lambda: _capsule_dir_mismatch.first_capsule(tmp_path))
    assert found == tmp_path / "run-1"


def test_the_hold_ledger_a_refusal_names(tmp_path: Path) -> None:
    root = tmp_path / "registries"

    def lost() -> str:
        for registry in ("r1", "r2"):
            (root / registry).mkdir(parents=True, exist_ok=True)
            (root / registry / HOLDS_FILENAME).write_text("")
        locations = HoldLocations(roots=[root])
        for registry in ("r1", "r2"):
            (root / registry / HOLDS_FILENAME).unlink()
        return locations.lost()[0][0]

    assert _same_both_ways(lost) == "r1"


def test_which_logs_of_one_moment_fit_in_a_support_bundle(tmp_path: Path) -> None:
    for name in ("a.log", "b.log", "c.log"):
        (tmp_path / name).write_text("0123456789\n")
        now = (tmp_path / "a.log").stat().st_mtime
        os.utime(tmp_path / name, (now, now))
    members = _same_both_ways(lambda: list(collect_recent_logs(1, 11, tmp_path).items()))
    assert members[0][0] == "logs/a.log"
    assert members[-1][1].index("b.log") < members[-1][1].index("c.log")


def test_the_snapshots_of_one_moment(tmp_path: Path) -> None:
    store = SnapshotStore3D(tmp_path)
    for name in ("w1", "w2", "w3"):
        (store.fine_dir / f"{name}.snap").write_bytes(b"")
        os.utime(store.fine_dir / f"{name}.snap", (1_000, 1_000))

    def look() -> list[str]:
        # ``glob`` keeps its own reference to the listing on some Python versions.
        listed = {store.fine_dir: [store.fine_dir / n for n in os.listdir(store.fine_dir)]}
        with patch.object(Path, "glob", lambda self, _pattern: iter(listed.get(self, []))):
            return [w["windowId"] for w in store.list_windows()]

    assert _same_both_ways(look) == ["w3", "w2", "w1"]


def test_the_pages_the_script_limit_leaves_out(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "index.html").write_text(f"<script>{name}()</script>")
    with patch.object(csp, "MAX_HTML_FILES", 1):
        hashes = _same_both_ways(lambda: csp.inline_script_hashes(tmp_path))
    assert len(hashes) == 1
