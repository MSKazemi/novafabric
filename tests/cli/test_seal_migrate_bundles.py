"""``nova seal migrate-bundles`` copies bundles from the older locations into the written one.

A preview unless ``--apply`` is given. It copies: it never moves, deletes or overwrites a file.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.main import app

CAPSULE = "cap-migrate"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.delenv("NOVAFABRIC_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    return user


def _write_root(home: Path) -> Path:
    return home / ".local" / "share" / "novafabric"


def _old_root(home: Path) -> Path:
    return home / ".novafabric"


def _bundle(root: Path, kind: str, name: str, text: str, capsule: str = CAPSULE) -> Path:
    path = root / "promote" / capsule / kind / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _migrate(*args: str) -> Result:
    result = CliRunner().invoke(app, ["seal", "migrate-bundles", *args])
    assert "Traceback" not in result.output, result.output
    return result


def _copy_of(home: Path, source: Path) -> Path:
    return _write_root(home) / source.relative_to(_old_root(home))


def test_without_apply_it_lists_the_files_and_writes_nothing(home: Path) -> None:
    source = _bundle(_old_root(home), "bypass", "b-1", "{}")

    result = _migrate()

    assert result.exit_code == 0, result.output
    assert str(source) in result.output
    assert "--apply" in result.output
    assert not _write_root(home).exists()


def test_apply_copies_every_kind_and_keeps_the_originals(home: Path) -> None:
    sources = [
        _bundle(_old_root(home), kind, f"{kind}-1", f'{{"k": "{kind}"}}')
        for kind in ("proposal", "approval", "bypass")
    ]
    sources[0].chmod(0o600)

    result = _migrate("--apply")

    assert result.exit_code == 0, result.output
    for source in sources:
        assert source.is_file()
        assert _copy_of(home, source).read_bytes() == source.read_bytes()
    assert _copy_of(home, sources[0]).stat().st_mode & 0o077 == 0
    assert not list(_write_root(home).rglob("*.staged"))


def test_a_second_run_has_nothing_left_to_copy(home: Path) -> None:
    _bundle(_old_root(home), "proposal", "p-1", "{}")
    assert _migrate("--apply").exit_code == 0

    result = _migrate("--apply")

    assert result.exit_code == 0, result.output
    assert "Nothing to copy" in result.output


def test_a_different_file_at_the_destination_is_never_overwritten(home: Path) -> None:
    source = _bundle(_old_root(home), "approval", "a-1", '{"v": "old"}')
    kept = _bundle(_write_root(home), "approval", "a-1", '{"v": "new"}')
    other = _bundle(_old_root(home), "approval", "a-2", '{"v": "copied"}')

    result = _migrate("--apply")

    assert result.exit_code == 1, result.output
    assert "conflict" in result.output
    assert str(source) in result.output
    assert kept.read_text() == '{"v": "new"}'
    assert source.read_text() == '{"v": "old"}'
    assert _copy_of(home, other).is_file()


def test_both_old_locations_are_read(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    _bundle(_old_root(home), "bypass", "b-1", "{}")
    _bundle(_write_root(home), "proposal", "p-1", "{}")

    assert _migrate("--apply").exit_code == 0

    target = tmp_path / "xdg" / "novafabric" / "promote" / CAPSULE
    assert (target / "bypass" / "b-1.json").is_file()
    assert (target / "proposal" / "p-1.json").is_file()


def test_two_old_locations_that_disagree_are_reported(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    _bundle(_old_root(home), "proposal", "p-1", '{"v": "server"}')
    _bundle(_write_root(home), "proposal", "p-1", '{"v": "cli"}')

    preview = _migrate()
    result = _migrate("--apply")

    assert preview.exit_code == result.exit_code == 1, preview.output + result.output
    copied = tmp_path / "xdg" / "novafabric" / "promote" / CAPSULE / "proposal" / "p-1.json"
    # The one that was being read (the first old location) is the one copied.
    assert copied.read_text() == '{"v": "server"}'


def test_a_symbolic_link_is_reported_and_not_followed(home: Path, tmp_path: Path) -> None:
    secret = tmp_path / "elsewhere.json"
    secret.write_text("{}")
    folder = _old_root(home) / "promote" / CAPSULE / "proposal"
    folder.mkdir(parents=True)
    (folder / "link.json").symlink_to(secret)

    result = _migrate("--apply")

    assert result.exit_code == 1, result.output
    assert "symbolic link" in result.output
    assert not (_write_root(home) / "promote" / CAPSULE / "proposal" / "link.json").exists()


def test_with_novafabric_home_set_there_is_nothing_to_copy(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova"))
    _bundle(_old_root(home), "proposal", "p-1", "{}")

    result = _migrate("--apply")

    assert result.exit_code == 0, result.output
    assert "Nothing to copy" in result.output
    assert not (tmp_path / "nova" / "promote").exists()
