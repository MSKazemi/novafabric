"""`nova lineage import` files a capsule under its run id, not under its folder name."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture import _run_lock
from novafabric.cli.main import app
from novafabric.kg.spkg.provo_mapping import read_lineage_edges
from novafabric.lineage._importer import import_capsule_dir, index_capsule_lineage
from novafabric.lineage._store import LineageStore

RUN_A = "01KD0000000000000000000AAA"
RUN_B = "01KD0000000000000000000BBB"


def _edge(edge_id: str, run_id: str, ref: str = "m@v1") -> dict[str, object]:
    return {
        "edge_id": edge_id,
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": run_id},
        "target": {"kind": "asset", "asset_ref": ref, "registry": "local"},
        "direction": "source_to_target",
        "confidence": "observed",
        "emitter": {"name": "novafabric", "version": "0.122.0"},
        "capsule_run_id": run_id,
        "schema_version": "0.1.0",
        "created_at": "2026-12-20T00:00:00Z",
    }


def _capsule(path: Path, run_id: str | None, *edges: dict[str, object]) -> Path:
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(f"run_id: {run_id}\n" if run_id else "status: success\n")
    (path / "lineage.jsonl").write_text("".join(json.dumps(e) + "\n" for e in edges))
    return path


def _import_as_0_122(capsule: Path, db: Path) -> None:
    """Up to 0.122.0 the key was always the folder name."""
    index_capsule_lineage(capsule, db_path=db, run_id=capsule.name)


def _rows(db: Path) -> dict[str, str]:
    with sqlite3.connect(db) as conn:
        return dict(conn.execute("SELECT edge_id, capsule_run_id FROM lineage_edges"))


def _nodes(db: Path) -> dict[str, str]:
    with sqlite3.connect(db) as conn:
        return dict(conn.execute("SELECT ref, first_seen_capsule_run_id FROM lineage_nodes"))


def test_a_renamed_capsule_is_filed_under_its_run_id(tmp_path: Path) -> None:
    db = tmp_path / "db"
    result = index_capsule_lineage(
        _capsule(tmp_path / "my-run", RUN_A, _edge("a1", RUN_A)), db_path=db
    )

    assert (result.capsule_run_id, result.folder) == (RUN_A, "my-run")
    assert not result.run_id_from_folder
    assert _rows(db) == {"a1": RUN_A}
    assert set(_nodes(db)) == {RUN_A, "local:m@v1"}


def test_rows_stored_under_the_folder_name_are_replaced(tmp_path: Path) -> None:
    db = tmp_path / "db"
    capsule = _capsule(
        tmp_path / "my-run", RUN_A, _edge("a1", RUN_A), _edge("a2", RUN_A, "d@v1")
    )
    _import_as_0_122(capsule, db)
    assert _rows(db) == {"a1": "my-run", "a2": "my-run"}
    # An edge the capsule has no longer must not stay behind as the second run.
    (capsule / "lineage.jsonl").write_text(json.dumps(_edge("a1", RUN_A)) + "\n")

    assert not index_capsule_lineage(capsule, db_path=db).skipped

    assert _rows(db) == {"a1": RUN_A}
    assert "my-run" not in _nodes(db)
    assert set(_nodes(db).values()) == {RUN_A}


def test_the_original_capsule_replaces_rows_of_its_renamed_copy(tmp_path: Path) -> None:
    db = tmp_path / "db"
    copy = _capsule(tmp_path / "cust" / "my-run", RUN_A, _edge("a1", RUN_A))
    _import_as_0_122(copy, db)
    original = shutil.copytree(copy, tmp_path / "runs" / RUN_A)

    result = index_capsule_lineage(original, db_path=db)

    assert not result.skipped, result.warning
    assert _rows(db) == {"a1": RUN_A}
    assert "my-run" not in _nodes(db)


def test_an_edgeless_capsule_loses_the_node_of_its_folder(tmp_path: Path) -> None:
    db = tmp_path / "db"
    capsule = _capsule(tmp_path / "empty", RUN_A)
    _import_as_0_122(capsule, db)

    index_capsule_lineage(capsule, db_path=db)

    assert set(_nodes(db)) == {RUN_A}


def test_another_run_under_the_same_folder_name_is_kept(tmp_path: Path) -> None:
    db = tmp_path / "db"
    _import_as_0_122(_capsule(tmp_path / "x" / "job", RUN_B, _edge("b1", RUN_B)), db)

    index_capsule_lineage(
        _capsule(tmp_path / "y" / "job", RUN_A, _edge("a1", RUN_A)), db_path=db
    )

    assert _rows(db) == {"b1": "job", "a1": RUN_A}


def test_a_folder_named_after_another_real_run_does_not_touch_that_run(tmp_path: Path) -> None:
    db = tmp_path / "db"
    index_capsule_lineage(_capsule(tmp_path / "x" / RUN_B, RUN_B), db_path=db)

    index_capsule_lineage(
        _capsule(tmp_path / "y" / RUN_B, RUN_A, _edge("a1", RUN_A)), db_path=db
    )

    assert set(_nodes(db)) == {RUN_A, RUN_B, "local:m@v1"}


def test_a_different_capsule_that_names_an_indexed_run_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "db"
    index_capsule_lineage(_capsule(tmp_path / RUN_A, RUN_A, _edge("a1", RUN_A)), db_path=db)

    result = index_capsule_lineage(
        _capsule(tmp_path / "x" / "other", RUN_A, _edge("z1", RUN_A)), db_path=db
    )

    assert result.skipped
    assert "already indexed from another capsule" in (result.warning or "")
    assert _rows(db) == {"a1": RUN_A}


def test_a_capsule_with_edges_copied_from_another_run_takes_nothing(tmp_path: Path) -> None:
    db = tmp_path / "db"
    index_capsule_lineage(_capsule(tmp_path / RUN_A, RUN_A, _edge("a1", RUN_A)), db_path=db)

    result = index_capsule_lineage(
        _capsule(tmp_path / RUN_B, RUN_B, _edge("a1", RUN_A)), db_path=db
    )

    assert result.skipped
    assert _rows(db) == {"a1": RUN_A}


@pytest.mark.parametrize("copy_name", ["00-older", "zz-older"])
def test_a_partial_copy_beside_the_run_does_not_replace_it(tmp_path: Path, copy_name: str) -> None:
    runs = tmp_path / "runs"
    _capsule(runs / RUN_A, RUN_A, _edge("a1", RUN_A), _edge("a2", RUN_A, "d@v1"))
    _capsule(runs / copy_name, RUN_A, _edge("a1", RUN_A))

    results = {r.folder: r for r in import_capsule_dir(runs, db_path=tmp_path / "db")}

    assert results[copy_name].skipped
    assert "copy of" in (results[copy_name].warning or "")
    assert _rows(tmp_path / "db") == {"a1": RUN_A, "a2": RUN_A}


def test_a_failed_import_keeps_the_old_rows(tmp_path: Path) -> None:
    db = tmp_path / "db"
    capsule = _capsule(tmp_path / "my-run", RUN_A, _edge("a1", RUN_A))
    _import_as_0_122(capsule, db)
    index_capsule_lineage(_capsule(tmp_path / RUN_B, RUN_B, _edge("b1", RUN_B)), db_path=db)
    with (capsule / "lineage.jsonl").open("a") as fh:
        fh.write(json.dumps(_edge("b1", RUN_B)) + "\n")  # held by the other run

    assert index_capsule_lineage(capsule, db_path=db).skipped

    assert _rows(db) == {"a1": "my-run", "b1": RUN_B}
    assert "my-run" in _nodes(db)


def test_the_command_says_when_it_used_the_folder_name(tmp_path: Path) -> None:
    named = _capsule(tmp_path / "s" / "my-run", RUN_A, _edge("a1", RUN_A))
    plain = _capsule(tmp_path / "s" / "plain", None, _edge("p1", "plain"))

    first = CliRunner().invoke(app, ["lineage", "import", str(named)])
    second = CliRunner().invoke(app, ["lineage", "import", str(plain)])

    assert (first.exit_code, second.exit_code) == (0, 0)
    assert f"indexed {RUN_A} from my-run" in first.output
    assert "Note:" not in first.output
    assert "indexed plain (" in second.output
    assert "names no run_id; its folder name is used" in second.stderr
    with LineageStore() as store:
        assert not store.has_node("my-run")


def test_provenance_edges_without_a_run_id_take_the_manifest_one(tmp_path: Path) -> None:
    edge = _edge("a1", RUN_A)
    del edge["capsule_run_id"]

    named = read_lineage_edges(_capsule(tmp_path / "my-run", RUN_A, edge))
    plain = read_lineage_edges(_capsule(tmp_path / "plain", None, edge))

    assert named[0]["capsule_run_id"] == RUN_A
    assert plain[0]["capsule_run_id"] == "plain"


def test_a_trimmed_copy_elsewhere_does_not_replace_the_run(tmp_path: Path) -> None:
    db = tmp_path / "db"
    edges = [_edge("a1", RUN_A), _edge("a2", RUN_A, "d@v1"), _edge("a3", RUN_A, "t@v1")]
    index_capsule_lineage(_capsule(tmp_path / "runs" / RUN_A, RUN_A, *edges), db_path=db)

    result = index_capsule_lineage(
        _capsule(tmp_path / "x" / "copy", RUN_A, edges[0]), db_path=db
    )

    assert result.skipped
    assert "2 of its 3 edge(s) are not in this one" in (result.warning or "")
    assert _rows(db) == {"a1": RUN_A, "a2": RUN_A, "a3": RUN_A}


def test_a_full_or_fuller_copy_elsewhere_is_indexed(tmp_path: Path) -> None:
    db = tmp_path / "db"
    first, second = _edge("a1", RUN_A), _edge("a2", RUN_A, "d@v1")
    index_capsule_lineage(_capsule(tmp_path / "x" / "trimmed", RUN_A, first), db_path=db)

    result = index_capsule_lineage(
        _capsule(tmp_path / "y" / "full", RUN_A, first, second), db_path=db
    )

    assert (result.skipped, result.edges_dropped) == (False, 0)
    assert _rows(db) == {"a1": RUN_A, "a2": RUN_A}


def test_a_trimmed_capsule_in_a_folder_named_after_the_run_is_reported(tmp_path: Path) -> None:
    full = _capsule(
        tmp_path / "x" / RUN_A, RUN_A, _edge("a1", RUN_A), _edge("a2", RUN_A, "d@v1")
    )
    trimmed = _capsule(tmp_path / "y" / RUN_A, RUN_A, _edge("a1", RUN_A))

    first = CliRunner().invoke(app, ["lineage", "import", str(full)])
    second = CliRunner().invoke(app, ["lineage", "import", str(trimmed)])

    assert (first.exit_code, second.exit_code) == (0, 0)
    assert "Warning" not in first.stderr
    assert f"1 edge(s) that the index had for {RUN_A} are not in this capsule" in second.stderr


def test_text_that_cannot_be_stored_skips_only_its_capsule(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    bad_id = _capsule(runs / "a-bad-id", RUN_B, _edge("b1", RUN_B))
    (bad_id / "capsule.yaml").write_text('run_id: "\\uD800x"\n')
    _capsule(runs / "b-bad-edge", RUN_B, _edge("b2", RUN_B, "\ud800@v1"))
    _capsule(runs / RUN_A, RUN_A, _edge("a1", RUN_A))

    outcome = CliRunner().invoke(app, ["lineage", "import", str(runs)])

    assert outcome.exit_code == 1
    assert outcome.exception is None or isinstance(outcome.exception, SystemExit)
    assert outcome.output.count("UTF-8 cannot store") == 2
    assert f"indexed {RUN_A}" in outcome.output
    results = {r.folder: r for r in import_capsule_dir(runs, db_path=tmp_path / "db")}
    assert [results[n].skipped for n in ("a-bad-id", "b-bad-edge", RUN_A)] == [True, True, False]
    assert _rows(tmp_path / "db") == {"a1": RUN_A}


@pytest.mark.parametrize("good", [True, False])
def test_a_folder_that_lost_its_capsule_yaml_is_named_and_exits_1(
    tmp_path: Path, good: bool
) -> None:
    runs = tmp_path / "runs"
    lost = _capsule(runs / "damaged", RUN_B, _edge("b1", RUN_B))
    (lost / "capsule.yaml").unlink()
    if good:
        _capsule(runs / "good", RUN_A, _edge("a1", RUN_A))
    # Plainly not capsules: they stay ignored.
    (runs / "empty").mkdir()
    (runs / "notes").mkdir()
    (runs / "notes" / "readme.txt").write_text("x")

    result = CliRunner().invoke(app, ["lineage", "import", str(runs)])

    assert result.exit_code == 1, result.output
    assert "damaged holds capsule records but no capsule.yaml" in result.stderr
    assert "empty" not in result.output and "notes" not in result.output
    assert (f"indexed {RUN_A}" in result.output) is good


@pytest.mark.skipif(not _run_lock.supported(), reason="needs the capture run lock")
def test_a_running_capture_is_noted_and_does_not_fail_the_import(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    _capsule(runs / "good", RUN_A, _edge("a1", RUN_A))
    live = _capsule(runs / "live", RUN_B, _edge("b1", RUN_B))
    (live / "capsule.yaml").unlink()
    held = _run_lock.take(runs, "live")
    try:
        result = CliRunner().invoke(app, ["lineage", "import", str(runs)])
    finally:
        _run_lock.release(runs, "live", held)

    assert result.exit_code == 0, result.output
    assert "live: capture running; not imported" in result.stderr
    assert f"indexed {RUN_A}" in result.output


@pytest.mark.skipif(os.name != "posix", reason="POSIX file names")
def test_a_folder_name_cannot_forge_import_lines(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    lost = _capsule(runs / "two\nError: FAKE", RUN_B, _edge("b1", RUN_B))
    (lost / "capsule.yaml").unlink()
    _capsule(runs / "ok\nok FAKE", RUN_A, _edge("a1", RUN_A))

    result = CliRunner().invoke(app, ["lineage", "import", str(runs)])

    assert result.exit_code == 1, result.output
    forged = [x for x in result.output.splitlines() if x.startswith(("Error: FAKE", "ok FAKE"))]
    assert not forged, result.output
    assert "two?Error: FAKE holds capsule records" in result.stderr
