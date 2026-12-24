"""A URL given where a local path is expected is refused, not used as a file name."""
from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from novafabric.backup.create import BackupCreateError, create_backup
from novafabric.cli.main import app

_SECRET = "pw-" + "do-not-print"
_URL = f"postgresql://reader:{_SECRET}@db.invalid/nova"


@pytest.mark.parametrize(
    ("args", "env"),
    [
        (["search", "anything", "--db-path", _URL], {}),
        (["search", "anything"], {"NOVAFABRIC_DB_PATH": _URL}),
        (["search", "--reindex", "--capsule-dir", _URL], {}),
    ],
)
def test_search_refuses_a_url_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], env: dict[str, str],
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    result = CliRunner().invoke(
        app, args, env={"NOVAFABRIC_HOME": str(tmp_path / "home"), "COLUMNS": "200", **env},
    )
    assert result.exit_code == 2, result.output
    assert "not a URL" in result.output
    assert _SECRET not in result.output
    assert list(work.iterdir()) == []


#: Path options that are not a store, a home or a database file (outputs, keys, a bundle
#: directory, a store id), and the two that take a Postgres DSN.
_NOT_REFUSED = {
    "--output-dir", "--bundle-dir", "--key-path", "--root", "--replay-dir", "--old-root",
    "--crl-dir", "--store", "--i-accept-shared-capsule-store", "--sigstore",
    ("seal log verify", "--db"), ("ledger verify", "--merkle-db"),
}
_PATH_FLAG = re.compile(r"(^--|-)(db|home|store|dir|path|root)$")


def _path_options(command: Any, words: list[str]) -> Iterator[tuple[list[str], Any, Any, str]]:
    """``(words, command, option, flag)`` for every store, home or database option."""
    for name, child in sorted(getattr(command, "commands", {}).items()):
        yield from _path_options(child, [*words, name])
    for option in command.params:
        if getattr(option, "param_type_name", "") != "option":
            continue
        flag = max(option.opts, key=len)
        if (_PATH_FLAG.search(flag) or flag == "--target-db") and not (
            flag in _NOT_REFUSED or (" ".join(words), flag) in _NOT_REFUSED
        ):
            yield words, command, option, flag


def _required(command: Any, skip: Any, existing_dir: Path, existing_file: Path) -> list[str]:
    """Placeholder values for the other required parameters of *command*."""
    options: list[str] = []
    arguments: list[str] = []  # last: a command to run takes everything after it
    for param in command.params:
        if param is skip or not param.required:
            continue
        value = "higher-better" if param.name == "direction" else "1"
        if "capsule" in param.name or param.name.endswith(("dir", "path")):
            value = str(existing_dir)
        if param.name in ("index", "public_key", "source"):
            value = str(existing_file)
        if param.param_type_name == "option":
            options += [max(param.opts, key=len), value]
        else:
            arguments.append(value)
    return options + arguments


_CASES = [
    pytest.param(words, command, option, flag, id=" ".join([*words, flag]))
    for words, command, option, flag in _path_options(typer.main.get_command(app), [])
]


def test_every_kind_of_path_option_is_covered_by_the_sweep() -> None:
    swept = {" ".join([*case.values[0], case.values[3]]) for case in _CASES}
    assert {
        "capsule delete --capsule-dir", "backup create --home", "kg audit --path",
        "restore --home", "seal init --home", "server api-key create --db-path",
    } <= swept


@pytest.mark.parametrize(("words", "command", "option", "flag"), _CASES)
def test_a_store_home_or_database_option_refuses_a_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    words: list[str],
    command: Any,
    option: Any,
    flag: str,
) -> None:
    work, existing = tmp_path / "work", tmp_path / "existing"
    work.mkdir()
    existing.mkdir()
    (tmp_path / "file").write_text("x")
    monkeypatch.chdir(work)
    args = [*words, flag, _URL, *_required(command, option, existing, tmp_path / "file")]

    result = CliRunner().invoke(
        app, args, env={"NOVAFABRIC_HOME": str(tmp_path / "home"), "COLUMNS": "200"},
    )

    assert _SECRET not in result.output
    assert result.exit_code == 2, result.output
    assert "not a URL" in result.output
    assert list(work.iterdir()) == []


@pytest.mark.parametrize("home", [_URL, "postgresql:/reader:" + _SECRET + "@db.invalid/nova"])
def test_create_backup_refuses_a_url_as_home(tmp_path: Path, home: str) -> None:
    with pytest.raises(BackupCreateError) as refused:
        create_backup(tmp_path / "set.tar.gz", home=Path(home))

    assert "not a URL" in str(refused.value)
    assert _SECRET not in str(refused.value)
    assert not (tmp_path / "set.tar.gz").exists()
