"""``nova experiment run``: a mistake in an option is refused before any item runs."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.delenv("NOVAFABRIC_EXPERIMENTS_DIR", raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def dataset(tmp_path: Path) -> Path:
    path = tmp_path / "items.jsonl"
    path.write_text('{"item_id": "a", "input": "1", "expected": "1"}\n')
    return path


def _refused(tmp_path: Path, dataset: Path, *options: str, words: tuple[str, ...]) -> None:
    """The run ends with exit 2 and one message, and the target never ran."""
    ran = tmp_path / "ran"
    args = ["experiment", "run", "--dataset", str(dataset), "--target", "agent@1", *options]
    result = runner.invoke(app, [*args, "--", "touch", str(ran)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    for word in words:
        assert word in result.output
    assert not ran.exists()


def test_a_deeply_nested_item_names_its_line(tmp_path: Path, dataset: Path) -> None:
    dataset.write_text('{"item_id": "a"}\n' + "[" * 200_000 + "\n")
    _refused(tmp_path, dataset, words=(":2:", "nested too deeply"))


def test_a_number_with_too_many_digits_names_its_line(tmp_path: Path, dataset: Path) -> None:
    dataset.write_text('{"item_id": "a", "input": ' + "9" * 6000 + "}\n")
    _refused(tmp_path, dataset, words=(":1:", "too many digits"))


def test_a_path_that_looks_like_markup_is_printed_as_it_is(tmp_path: Path) -> None:
    _refused(tmp_path, Path("x[/red]y.jsonl"), words=("x[/red]y.jsonl",))


@pytest.mark.parametrize("out", ["dir", "loop", "file/record.json", "items.jsonl"])
def test_an_unusable_out_is_refused_before_the_items(
    tmp_path: Path, dataset: Path, out: str
) -> None:
    (tmp_path / "dir").mkdir()
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / "file").write_text("")
    before = dataset.read_bytes()
    _refused(tmp_path, dataset, "--out", out, words=("--out cannot be written",))
    assert dataset.read_bytes() == before


@pytest.mark.parametrize("store", ["file", "loop", "nowhere"])
def test_an_unusable_store_is_refused_before_the_items(
    tmp_path: Path, dataset: Path, store: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "file").write_text("")
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / "nowhere").symlink_to("missing")
    option = ("--experiments-dir", store)
    _refused(tmp_path, dataset, *option, words=("--experiments-dir cannot be written",))
    monkeypatch.setenv("NOVAFABRIC_EXPERIMENTS_DIR", store)
    _refused(tmp_path, dataset, words=("NOVAFABRIC_EXPERIMENTS_DIR cannot be written",))


@pytest.mark.parametrize("option", ["--metric", "--runs-dir", "--experiments-dir"])
def test_an_empty_option_is_refused(tmp_path: Path, dataset: Path, option: str) -> None:
    _refused(tmp_path, dataset, option, "", words=("must not be empty",))


def test_new_directories_are_still_created(tmp_path: Path, dataset: Path) -> None:
    args = ["experiment", "run", "--dataset", str(dataset), "--target", "agent@1"]
    args += ["--experiments-dir", "new/store", "--out", "new/copy/record.json"]
    result = runner.invoke(app, [*args, "--", "printf", "1"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "new" / "copy" / "record.json").is_file()
    assert len(list((tmp_path / "new" / "store").glob("*.json"))) == 1
