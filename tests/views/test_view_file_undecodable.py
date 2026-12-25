"""A view file the parsers reject with ValueError or RecursionError is skipped (ADR-0130).

``json.loads`` and ``yaml.safe_load`` both raise a plain ``ValueError`` (not
``JSONDecodeError`` / ``YAMLError``) for an integer past Python's 4300-digit
conversion limit, and ``RecursionError`` for deeply nested input. Uncaught, one
such file crashed ``nova view list``, every lookup by name and
``GET /api/views`` instead of being reported and skipped like a corrupt view.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.views import (
    SavedView,
    ViewNotFoundError,
    ViewParseError,
    list_views,
    load_view,
    save_view,
)
from novafabric.views.store import resolve_view_file

_DEPTH = 100_000
_BIG_INT = "9" * 5000

# filename -> body that one of the two parsers cannot turn into an object.
_UNDECODABLE: dict[str, str] = {
    "big.json": '{"view_id": "big", "n": ' + _BIG_INT + "}",
    "big.yaml": "view_id: big\nn: " + _BIG_INT + "\n",
    "deep.json": "[" * _DEPTH + "]" * _DEPTH,
    "deep.yaml": "[" * _DEPTH + "]" * _DEPTH + "\n",
    # These parse, but the loaded view has no JSON form.
    "huge-hex.yaml": "view_id: huge\nname: huge\ncreated_at: '2026-07-15T10:00:00Z'\nquery: {a: 0x" + "f" * 8000 + "}\n",
    "surrogate.json": '{"view_id": "lone", "name": "lone", "created_at": "2026-07-15T10:00:00Z", "query": {"a": "\\ud800"}}',
}


def _view(view_id: str = "good-view", name: str = "Good view") -> SavedView:
    return SavedView.model_validate(
        {
            "view_id": view_id,
            "name": name,
            "query": {"select": ["count()"]},
            "created_at": "2026-07-15T10:00:00Z",
        }
    )


def _with_bad_file(views_dir: Path, filename: str) -> Path:
    save_view(_view(), views_dir)
    bad = views_dir / filename
    bad.write_text(_UNDECODABLE[filename], encoding="utf-8")
    return bad


@pytest.mark.parametrize("filename", sorted(_UNDECODABLE))
def test_list_skips_the_file_and_keeps_the_good_one(views_dir: Path, filename: str) -> None:
    _with_bad_file(views_dir, filename)

    views, warnings = list_views(views_dir)

    assert [v.view_id for v in views] == ["good-view"]
    assert len(warnings) == 1
    assert filename in warnings[0]


def test_an_oversized_integer_is_named_in_the_warning(views_dir: Path) -> None:
    _with_bad_file(views_dir, "big.json")
    _, [warning] = list_views(views_dir)
    assert "cannot be parsed" in warning


def test_deep_nesting_is_named_in_the_warning(views_dir: Path) -> None:
    _with_bad_file(views_dir, "deep.yaml")
    _, [warning] = list_views(views_dir)
    assert "nested too deeply" in warning


@pytest.mark.parametrize("filename", ["big.yaml", "deep.json"])
def test_lookup_by_name_scans_past_the_file(views_dir: Path, filename: str) -> None:
    # Both names sort before "good-view", so the scan meets the bad file first.
    _with_bad_file(views_dir, filename)

    assert resolve_view_file("Good view", views_dir).name == "good-view.yaml"
    assert load_view("Good view", views_dir).view_id == "good-view"


def test_unknown_name_is_not_found_not_a_crash(views_dir: Path) -> None:
    _with_bad_file(views_dir, "deep.json")
    with pytest.raises(ViewNotFoundError):
        load_view("no such view", views_dir)


@pytest.mark.parametrize(
    ("filename", "message"),
    [("big.json", "cannot be parsed"), ("deep.yaml", "nested too deeply")],
)
def test_loading_the_file_directly_is_a_parse_error(
    views_dir: Path, filename: str, message: str
) -> None:
    _with_bad_file(views_dir, filename)
    with pytest.raises(ViewParseError, match=message):
        load_view(Path(filename).stem, views_dir)


def test_forced_save_replaces_an_undecodable_file_of_the_same_id(views_dir: Path) -> None:
    views_dir.mkdir(parents=True)
    (views_dir / "good-view.json").write_text(_UNDECODABLE["big.json"], encoding="utf-8")

    save_view(_view(), views_dir, force=True)

    assert load_view("good-view", views_dir).name == "Good view"
    assert not (views_dir / "good-view.json").exists()


def test_view_list_cli_warns_and_still_lists(views_dir: Path) -> None:
    _with_bad_file(views_dir, "deep.json")

    result = CliRunner().invoke(app, ["view", "list", "--views-dir", str(views_dir)])

    assert result.exit_code == 0, result.output
    assert "good-view" in result.stdout
    assert "Warning: skipped unreadable view" in result.stderr
    assert "deep.json" in result.stderr
