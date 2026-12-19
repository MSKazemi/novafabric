"""One capsule that cannot be indexed is skipped and named, not fatal to the store.

A capsule whose manifest holds only ``run_id``, ``schema_version`` and
``status`` (no ``created_at``) used to fail every query over the directory it
sat in.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.drift.collect import CollectError, collect_runs
from novafabric.export_blob.service import select_capsules
from novafabric.query import QueryIndexError, build_plan, run_query, select_run_ids
from novafabric.query.cache import scan_capsule_dir_cached
from novafabric.query.indexer import find_capsule, scan_capsule_dir
from novafabric.query.model import Scope

runner = CliRunner()

GOOD = ("good-a", "good-b")


def _write(base: Path, name: str, manifest: str | dict[str, Any]) -> Path:
    capsule = base / name
    capsule.mkdir()
    text = manifest if isinstance(manifest, str) else yaml.safe_dump(manifest)
    (capsule / "capsule.yaml").write_text(text)
    return capsule


def _good(base: Path, name: str, **extra: Any) -> Path:
    return _write(
        base,
        name,
        {
            "schema_version": "0.1.0",
            "run_id": name,
            "status": "success",
            "created_at": "2026-07-10T12:00:00Z",
            **extra,
        },
    )


def _bare(base: Path, name: str = "bad-bare") -> Path:
    """The reported shape: no ``created_at``."""
    return _write(base, name, {"schema_version": "0.1.0", "run_id": name, "status": "success"})


@pytest.fixture
def store(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    for name in GOOD:
        _good(base, name)
    _bare(base)
    return base


def _count(result: dict[str, Any]) -> int:
    (row,) = result["rows"]
    return int(row["count()"])


@pytest.mark.parametrize("use_cache", [False, True, True], ids=["no-cache", "cold", "warm"])
def test_query_answers_from_the_good_capsules_and_names_the_bad_one(
    store: Path, use_cache: bool
) -> None:
    scan_capsule_dir_cached(store)  # for the warm case: the cache is populated
    result = run_query(build_plan(select="count()"), store, use_cache=use_cache)
    assert _count(result) == 2
    assert result["index"]["capsule_count"] == 2
    assert result["unusable_capsules"] == {"total": 1, "capsule_ids": ["bad-bare"]}


def test_a_clean_store_has_no_unusable_field(tmp_path: Path) -> None:
    _good(tmp_path, "good-a")
    assert "unusable_capsules" not in run_query(build_plan(select="count()"), tmp_path)


@pytest.mark.parametrize(
    "damage",
    [
        {"capsule.yaml": "{not yaml"},
        {"capsule.yaml": "- a list\n"},
        {"model-calls.jsonl": "{broken\n"},
        {"scores.jsonl": "{broken\n"},
    ],
    ids=["bad-yaml", "not-a-mapping", "bad-model-call", "bad-score"],
)
def test_other_damage_is_skipped_and_named_too(
    tmp_path: Path, damage: dict[str, str]
) -> None:
    _good(tmp_path, "good-a")
    broken = _good(tmp_path, "zz-broken")
    for name, text in damage.items():
        (broken / name).write_text(text)
    rows = scan_capsule_dir(tmp_path)
    assert rows.capsule_count == 1
    assert [u.capsule_id for u in rows.unusable] == ["zz-broken"]
    assert rows.unusable[0].reason


def test_a_cached_capsule_that_turns_unusable_is_not_served_from_the_cache(
    tmp_path: Path,
) -> None:
    _good(tmp_path, "good-a")
    turning = _good(tmp_path, "turning")
    assert scan_capsule_dir_cached(tmp_path).capsule_count == 2
    (turning / "model-calls.jsonl").write_text("{broken\n")
    rows = scan_capsule_dir_cached(tmp_path)
    assert rows.capsule_count == 1
    assert {c.run_id for c in rows.calls} == {"good-a"}
    assert [u.capsule_id for u in rows.unusable] == ["turning"]


def test_the_listed_ids_are_bounded_and_the_total_is_not(tmp_path: Path) -> None:
    for i in range(105):
        _bare(tmp_path, f"bad-{i:03d}")
    result = run_query(build_plan(select="count()"), tmp_path)
    assert result["unusable_capsules"]["total"] == 105
    assert len(result["unusable_capsules"]["capsule_ids"]) == 100
    assert result["unusable_capsules"]["capsule_ids"][0] == "bad-000"


def test_a_tree_result_with_a_skipped_capsule_is_not_called_complete(store: Path) -> None:
    result = run_query(build_plan(select="count()", scope="tree"), store)
    assert result["tree_scope"]["complete"] is False
    assert any("unusable" in r for r in result["tree_scope"]["incomplete_reasons"])


def test_run_selection_names_the_skipped_capsule(store: Path) -> None:
    selection = select_run_ids((), store)
    assert sorted(selection.run_ids) == list(GOOD)
    assert selection.unusable == ("bad-bare",)
    assert selection.incomplete_reasons == ()
    tree = select_run_ids((), store, scope=Scope.TREE)
    assert any("unusable" in r for r in tree.incomplete_reasons)


def test_an_unusable_sibling_does_not_hide_a_capsule_asked_for_by_id(tmp_path: Path) -> None:
    _write(tmp_path, "aaa-broken", "{not yaml")
    good = _good(tmp_path, "good-a")
    assert find_capsule(tmp_path, "good-a") == good


def test_the_unusable_capsule_asked_for_by_name_fails_clearly(tmp_path: Path) -> None:
    _write(tmp_path, "aaa-broken", "{not yaml")
    with pytest.raises(QueryIndexError, match="aaa-broken"):
        find_capsule(tmp_path, "aaa-broken")
    # An id that is not found may be the one nobody could read: say so.
    with pytest.raises(QueryIndexError, match="aaa-broken"):
        find_capsule(tmp_path, "elsewhere")


def test_drift_collect_still_refuses_and_names_the_capsule(store: Path) -> None:
    """A drift sample with a run silently left out would read as evidence."""
    with pytest.raises(CollectError, match="bad-bare"):
        collect_runs(store, use_cache=False)


@pytest.mark.parametrize(
    "selector", [{"query": "status = success"}, {"since": "2026-01-01T00:00:00Z"}]
)
def test_a_filtered_batch_export_leaves_the_capsule_out_and_says_so(
    store: Path, selector: dict[str, str]
) -> None:
    selection = select_capsules(root=store, **selector)  # type: ignore[arg-type]
    assert [d.name for d in selection.capsule_dirs] == list(GOOD)
    assert selection.unusable == ("bad-bare",)


def test_cli_query_warns_on_stderr_and_puts_the_field_in_json(store: Path) -> None:
    args = ["query", "--select", "count()", "--capsule-dir", str(store)]
    table = runner.invoke(app, args)
    assert table.exit_code == 0, table.output
    assert "1 unusable capsule(s) were skipped" in table.stderr
    assert "bad-bare" in table.stderr
    as_json = runner.invoke(app, [*args, "--json"])
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.stdout)["unusable_capsules"]["capsule_ids"] == ["bad-bare"]


def test_cli_view_run_warns_too(store: Path, tmp_path: Path) -> None:
    views = tmp_path / "views"
    saved = runner.invoke(
        app, ["view", "save", "all", "--select", "count()", "--views-dir", str(views)]
    )
    assert saved.exit_code == 0, saved.output
    ran = runner.invoke(
        app,
        ["view", "run", "all", "--views-dir", str(views), "--capsule-dir", str(store)],
    )
    assert ran.exit_code == 0, ran.output
    assert "bad-bare" in ran.stderr


@pytest.mark.parametrize("scan", [scan_capsule_dir, scan_capsule_dir_cached])
def test_a_scan_warns_once_however_many_capsules_it_skips(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, scan: Any
) -> None:
    """A store with thousands of damaged capsules must not flood the log."""
    _good(tmp_path, "good-a")
    bad = [f"bad-{n:02d}" for n in range(12)]
    for name in bad:
        _write(tmp_path, name, {"schema_version": "0.1.0", "run_id": name, "status": "success"})

    with caplog.at_level("DEBUG", logger="novafabric.query"):
        scan(tmp_path)

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1, warnings
    assert "12 unusable capsule(s)" in warnings[0]
    assert "bad-00" in warnings[0] and "bad-11" not in warnings[0]
    debug = " ".join(r.getMessage() for r in caplog.records if r.levelname == "DEBUG")
    assert all(name in debug for name in bad)
