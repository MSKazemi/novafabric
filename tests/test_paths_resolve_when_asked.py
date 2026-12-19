"""State and config locations are resolved when asked, not when the module is imported.

A constant fixed at import names the real home even when a process (or a test) has moved
``HOME``, ``NOVAFABRIC_HOME`` or ``XDG_DATA_HOME`` since; a command run in that process then
writes outside the place it was told to use.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from typer.main import get_command

from novafabric import _paths
from novafabric.cli import login
from novafabric.cli.main import app
from novafabric.server import config as server_config
from novafabric.support_bundle import _collect

SRC = Path(__file__).resolve().parent.parent / "src" / "novafabric"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.delenv("NOVAFABRIC_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    return user


def test_the_seal_data_dir_is_the_old_default_when_nothing_is_set(home: Path) -> None:
    assert _paths.seal_data_dir() == home / ".local" / "share" / "novafabric"


def test_the_seal_data_dir_follows_xdg_data_home(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    assert _paths.seal_data_dir() == tmp_path / "xdg" / "novafabric"


@pytest.mark.parametrize("value", ["", "relative/dir"])
def test_an_empty_or_relative_xdg_data_home_is_ignored(
    home: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", value)

    assert _paths.seal_data_dir() == home / ".local" / "share" / "novafabric"


def test_novafabric_home_wins_over_xdg_data_home(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova"))

    assert _paths.seal_data_dir() == tmp_path / "nova"


def test_moving_home_after_import_moves_every_default(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("HOME", str(other))

    assert _paths.seal_data_dir() == other / ".local" / "share" / "novafabric"
    assert server_config.default_config_path() == other / ".config" / "novafabric" / "server.yaml"
    assert _collect.default_server_config_path() == server_config.default_config_path()
    assert login._cred_file() == other / ".config" / "novafabric" / "credentials.json"


def test_a_set_override_still_wins(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_config, "_DEFAULT_CONFIG_PATH", tmp_path / "s.yaml")
    monkeypatch.setattr(login, "_CRED_FILE", tmp_path / "c.json")

    assert server_config.default_config_path() == tmp_path / "s.yaml"
    assert login._cred_file() == tmp_path / "c.json"


def test_a_credentials_dir_override_still_moves_the_file(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(login, "_CRED_DIR", tmp_path / "cfg")

    assert login._cred_file() == tmp_path / "cfg" / "credentials.json"


def _data_dir_defaults() -> list[tuple[str, object]]:
    seal = get_command(app).commands["seal"]  # type: ignore[attr-defined]
    found: list[tuple[str, object]] = []
    for name in ("propose", "approve", "verify", "bypass"):
        option = next(p for p in seal.commands[name].params if p.name == "data_dir")
        found.append((f"seal {name}", option.default))
    export = get_command(app).commands["export-model-independence"]  # type: ignore[attr-defined]
    found.append(
        (
            "export-model-independence",
            next(p for p in export.params if p.name == "data_dir").default,
        )
    )
    return found


def test_no_data_dir_option_names_a_directory_at_import() -> None:
    defaults = _data_dir_defaults()

    assert len(defaults) == 5
    assert all(default is None for _, default in defaults), defaults


def _import_time_home_assignments() -> list[str]:
    """Module-level assignments and parameter defaults in src that ask for a home directory."""

    def asks_home(node: ast.AST) -> bool:
        return any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr in {"home", "expanduser"}
            for n in ast.walk(node)
        )

    found: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(SRC).as_posix()
        pending: list[ast.stmt] = list(tree.body)
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.If, ast.Try)):
                pending += node.body + node.orelse
            elif isinstance(node, ast.ClassDef):
                pending += node.body
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                if asks_home(node.value):
                    found.append(f"{rel}:{node.lineno}")
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defaults = [*fn.args.defaults, *(d for d in fn.args.kw_defaults if d)]
                found += [f"{rel}:{fn.lineno} (default)" for d in defaults if asks_home(d)]
    return found


def test_no_module_fixes_a_home_directory_at_import() -> None:
    assert _import_time_home_assignments() == []
