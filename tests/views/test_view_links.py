"""A view file that is a link is neither written nor read.

The views directory is committed to a project, so a clone can bring a link with it: a save
that followed one would write a file outside the directory.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from novafabric.views import (
    SavedView,
    ViewError,
    ViewExistsError,
    ViewNotFoundError,
    delete_view,
    list_views,
    load_view,
    save_view,
)


def _view(view_id: str = "linked") -> SavedView:
    return SavedView.model_validate(
        {
            "view_id": view_id,
            "name": view_id,
            "query": {"select": ["count()"]},
            "created_at": "2026-07-15T10:00:00Z",
        }
    )


@pytest.fixture
def outside(tmp_path: Path, views_dir: Path) -> Path:
    """A view file outside the views directory, linked as ``linked.yaml`` in it."""
    target = save_view(_view(), tmp_path / "elsewhere")
    views_dir.mkdir(parents=True)
    (views_dir / "linked.yaml").symlink_to(target)
    return target


@pytest.mark.parametrize("force", [False, True], ids=["plain", "force"])
@pytest.mark.parametrize("as_json", [False, True], ids=["yaml", "json"])
def test_save_refuses_a_linked_view_and_leaves_its_target(
    views_dir: Path, outside: Path, force: bool, as_json: bool
) -> None:
    before = outside.read_bytes()

    with pytest.raises(ViewError, match="is a link"):
        save_view(_view(), views_dir, force=force, as_json=as_json)

    assert outside.read_bytes() == before
    assert (views_dir / "linked.yaml").is_symlink()
    assert not (views_dir / "linked.json").exists()


def test_save_does_not_create_the_target_of_a_dangling_link(
    tmp_path: Path, views_dir: Path
) -> None:
    views_dir.mkdir(parents=True)
    target = tmp_path / "not-there"
    (views_dir / "linked.yaml").symlink_to(target)

    with pytest.raises(ViewError, match="is a link"):
        save_view(_view(), views_dir)

    assert not target.exists()


def test_save_over_a_hard_link_leaves_the_other_name(tmp_path: Path, views_dir: Path) -> None:
    other = tmp_path / "other.txt"
    other.write_text("kept\n")
    views_dir.mkdir(parents=True)
    (views_dir / "linked.yaml").hardlink_to(other)

    save_view(_view(), views_dir, force=True)

    assert other.read_text() == "kept\n"
    assert load_view("linked", views_dir).view_id == "linked"


def test_save_keeps_the_mode_of_the_file_it_replaces(views_dir: Path) -> None:
    path = save_view(_view(), views_dir)
    path.chmod(0o600)

    save_view(_view(), views_dir, force=True)

    assert path.stat().st_mode & 0o777 == 0o600


def test_a_linked_view_is_not_listed_and_is_named_in_a_warning(
    views_dir: Path, outside: Path
) -> None:
    save_view(_view("own"), views_dir)

    views, warnings = list_views(views_dir)

    assert [v.view_id for v in views] == ["own"]
    assert len(warnings) == 1 and "linked.yaml is a link" in warnings[0]


def test_a_linked_view_is_not_read(views_dir: Path, outside: Path) -> None:
    with pytest.raises(ViewError, match="is a link"):
        load_view("linked", views_dir)
    with pytest.raises(ViewNotFoundError):
        load_view("other", views_dir)


def test_delete_removes_the_link_not_its_target(views_dir: Path, outside: Path) -> None:
    delete_view("linked", views_dir)

    assert not (views_dir / "linked.yaml").is_symlink()
    assert outside.exists()


def test_two_saves_at_once_do_not_both_create_the_view(
    views_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The server saves in threads: the check for an existing view and the write are one step.
    from novafabric.capsule import _held

    monkeypatch.setattr(_held, "check_held_output", lambda *paths: time.sleep(0.2))

    def save() -> str:
        try:
            save_view(_view("same"), views_dir)
        except ViewExistsError:
            return "refused"
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted(f.result() for f in [pool.submit(save), pool.submit(save)])

    assert outcomes == ["refused", "saved"]


# ── a views directory that is a link ─────────────────────────────────────


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project directory that is not the home directory."""
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_VIEWS_DIR", raising=False)
    monkeypatch.chdir(project)
    return project


def _linked(project: Path, part: str, target: Path) -> Path:
    """Make ``.novafabric`` or ``.novafabric/views`` of *project* a link to *target*, which
    holds one view. Returns the directory the view file is in."""
    link = project / part
    held = target / "views" if part == ".novafabric" else target
    save_view(_view("theirs"), held)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    return held


@pytest.mark.parametrize("part", [".novafabric", ".novafabric/views"])
def test_nothing_is_saved_or_removed_through_a_linked_views_directory(
    tmp_path: Path, project: Path, part: str
) -> None:
    held = _linked(project, part, tmp_path / "elsewhere")

    with pytest.raises(ViewError, match="is a link"):
        save_view(_view("mine"))
    with pytest.raises(ViewError, match="is a link"):
        save_view(_view("theirs"), force=True)
    with pytest.raises(ViewError, match="is a link"):
        delete_view("theirs")

    assert [p.name for p in held.iterdir()] == ["theirs.yaml"]


def test_a_home_store_the_user_linked_still_works(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (tmp_path / "disk").mkdir()
    (home / ".novafabric").symlink_to(tmp_path / "disk", target_is_directory=True)
    monkeypatch.chdir(home)

    save_view(_view("mine"))

    assert (tmp_path / "disk" / "views" / "mine.yaml").is_file()
    delete_view("mine")
    assert not (tmp_path / "disk" / "views" / "mine.yaml").exists()


def test_the_directory_a_link_leads_to_can_be_named(tmp_path: Path, project: Path) -> None:
    held = _linked(project, ".novafabric/views", tmp_path / "elsewhere")

    save_view(_view("mine"), held)

    assert (held / "mine.yaml").is_file()


def test_a_linked_directory_of_another_name_is_followed(tmp_path: Path, project: Path) -> None:
    (tmp_path / "shared").mkdir()
    (project / "our-views").symlink_to(tmp_path / "shared", target_is_directory=True)

    save_view(_view("mine"), project / "our-views")

    assert (tmp_path / "shared" / "mine.yaml").is_file()
