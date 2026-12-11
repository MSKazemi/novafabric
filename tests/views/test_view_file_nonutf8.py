"""A view file that is not UTF-8 is skipped like any corrupt view (ADR-0130).

``read_text`` raises ``UnicodeDecodeError`` (a ``ValueError``, not an
``OSError``) on such a file. Uncaught, one stray file crashed ``nova view
list``, every lookup by name and ``GET /api/views`` instead of being reported
and skipped.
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

# Latin-1 "café" plus a lone continuation byte: invalid as UTF-8.
_NOT_UTF8 = b"view_id: caf\xe9\nname: \x80\n"


def _view(view_id: str = "good-view", name: str = "Good view") -> SavedView:
    return SavedView.model_validate(
        {
            "view_id": view_id,
            "name": name,
            "query": {"select": ["count()"]},
            "created_at": "2026-07-15T10:00:00Z",
        }
    )


def _with_bad_file(views_dir: Path, filename: str = "bad.yaml") -> Path:
    save_view(_view(), views_dir)
    bad = views_dir / filename
    bad.write_bytes(_NOT_UTF8)
    return bad


def test_list_skips_a_non_utf8_file_and_keeps_the_good_one(views_dir: Path) -> None:
    _with_bad_file(views_dir)

    views, warnings = list_views(views_dir)

    assert [v.view_id for v in views] == ["good-view"]
    assert len(warnings) == 1
    assert "bad.yaml" in warnings[0] and "not UTF-8" in warnings[0]


@pytest.mark.parametrize("filename", ["bad.yaml", "bad.yml", "bad.json"])
def test_every_view_suffix_is_covered(views_dir: Path, filename: str) -> None:
    _with_bad_file(views_dir, filename)
    views, warnings = list_views(views_dir)
    assert [v.view_id for v in views] == ["good-view"]
    assert len(warnings) == 1 and filename in warnings[0]


def test_lookup_by_name_scans_past_a_non_utf8_file(views_dir: Path) -> None:
    # "a-..." sorts before "good-view", so the scan meets the bad file first.
    _with_bad_file(views_dir, "a-bad.yaml")

    assert resolve_view_file("Good view", views_dir).name == "good-view.yaml"
    assert load_view("Good view", views_dir).view_id == "good-view"


def test_unknown_name_is_not_found_not_a_crash(views_dir: Path) -> None:
    _with_bad_file(views_dir)
    with pytest.raises(ViewNotFoundError):
        load_view("no such view", views_dir)


def test_loading_the_non_utf8_file_directly_is_a_parse_error(views_dir: Path) -> None:
    _with_bad_file(views_dir)
    with pytest.raises(ViewParseError, match="not UTF-8"):
        load_view("bad", views_dir)


def test_forced_save_replaces_a_non_utf8_file_of_the_same_id(views_dir: Path) -> None:
    views_dir.mkdir(parents=True)
    (views_dir / "good-view.yaml").write_bytes(_NOT_UTF8)

    save_view(_view(), views_dir, force=True)

    assert load_view("good-view", views_dir).name == "Good view"


def test_view_list_cli_warns_and_still_lists(views_dir: Path) -> None:
    _with_bad_file(views_dir)

    result = CliRunner().invoke(app, ["view", "list", "--views-dir", str(views_dir)])

    assert result.exit_code == 0, result.output
    assert "good-view" in result.stdout
    assert "Warning: skipped unreadable view" in result.stderr
    assert "bad.yaml" in result.stderr
