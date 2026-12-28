"""``nova <command>`` imports the module of that command, not of every command.

The process of ``nova capture`` starts before every captured run, so what it imports is
paid by every run. These tests look at ``sys.modules``, not at a clock.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import typer
import typer.main

from novafabric.cli._lazy import LazyTyper, lazy

_SRC = Path(__file__).resolve().parents[2] / "src"

#: Runs the CLI as the console script does, then says which modules it imported.
_RUN = """
import json, sys
out, sys.argv = sys.argv[1], ["nova", *sys.argv[2:]]
from novafabric.cli.main import app
code = 0
try:
    app()
except SystemExit as exc:
    code = exc.code or 0
with open(out, "w") as fh:
    json.dump({"code": code, "modules": sorted(sys.modules)}, fh)
"""


def _modules(tmp_path: Path, args: Sequence[str], **env: str) -> tuple[int, set[str]]:
    out = tmp_path / "modules.json"
    home = tmp_path / "home"
    done = subprocess.run(
        [sys.executable, "-c", _RUN, str(out), *args],
        capture_output=True, text=True, timeout=300, cwd=tmp_path,
        env={
            "PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(_SRC),
            "HOME": str(home), "NOVAFABRIC_HOME": str(home / "nf"),
            "XDG_DATA_HOME": str(home), "XDG_CONFIG_HOME": str(home),
            "XDG_STATE_HOME": str(home), **env,
        },
    )
    assert out.exists(), done.stderr
    found = json.loads(out.read_text())
    return found["code"], set(found["modules"])


def _commands(modules: set[str]) -> set[str]:
    """The command modules among *modules*: ``cli/_*.py`` holds shared helpers."""
    prefix = "novafabric.cli."
    names = {m.removeprefix(prefix) for m in modules if m.startswith(prefix)}
    return {n for n in names if not n.startswith("_")} - {"main", "help_panels"}


#: Imported by some other command, never needed to capture. ``openai`` and the rest are
#: what the workload may use; the process of ``nova capture`` itself never does.
_NOT_FOR_CAPTURE = (
    "aiohttp", "anthropic", "deepdiff", "duckdb", "fastapi", "jinja2", "jsonschema", "kuzu",
    "mcp", "networkx", "numpy", "openai", "psycopg", "pyarrow", "requests", "sqlalchemy",
    "uvicorn",
)
#: Needed to seal, export, replay or deliver a webhook, which an unsealed capture does not.
_NOT_FOR_AN_UNSEALED_CAPTURE = (
    "cryptography", "httpx", "novafabric.compliance", "novafabric.replay._engine",
    "novafabric.trust",
)


def test_nova_capture_imports_only_what_a_capture_needs(tmp_path: Path) -> None:
    code, modules = _modules(tmp_path, ["capture", "--no-daemon", "--", "true"])
    assert code == 0
    assert "novafabric.capture.orchestrator" in modules
    assert _commands(modules) == {"capture"}
    assert not {m for m in _NOT_FOR_CAPTURE if m in modules}
    assert not {m for m in _NOT_FOR_AN_UNSEALED_CAPTURE if m in modules}


@pytest.mark.parametrize("where", ["home", "environment"])
def test_a_seal_configuration_is_never_overlooked(tmp_path: Path, where: str) -> None:
    """NovaSeal is not imported to learn that there is no configuration; any one is read."""
    probe = (
        "import sys\n"
        "from pathlib import Path\n"
        "from novafabric.capture.finalize import seal_capsule\n"
        "print(seal_capsule(Path(sys.argv[1]), {}), 'novafabric.trust' in sys.modules)\n"
    )
    home = tmp_path / "nf"
    home.mkdir()
    env = {
        "PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(_SRC), "HOME": str(tmp_path),
        "NOVAFABRIC_HOME": str(home),
    }

    def seal() -> str:
        return subprocess.run(
            [sys.executable, "-c", probe, str(tmp_path / "capsule")], check=True,
            capture_output=True, text=True, timeout=300, cwd=tmp_path, env=env,
        ).stdout

    assert seal() == "None False\n"
    if where == "home":
        (home / "novaseal.yaml").write_text("no_such_key: 1\n")
        reason = "unknown key"
    else:
        env["NOVAFABRIC_SEAL_CONFIG"] = str(tmp_path / "missing.yaml")
        reason = "points to missing file"
    said = seal()
    assert said.startswith("NovaSeal config error") and reason in said


def test_the_root_command_and_the_guard_share_the_refusal_and_the_notes(tmp_path: Path) -> None:
    from novafabric import _export_refusal
    from novafabric.compliance.export import _seal_guard

    assert _seal_guard.CapsuleSealInvalidError is _export_refusal.CapsuleSealInvalidError
    with _export_refusal.collect_export_notes() as notes:
        _seal_guard.add_export_note("left out")
    assert notes == ["left out"]
    assert issubclass(_seal_guard.CapsuleUnredactedError, _export_refusal.CapsuleSealInvalidError)
    text = str(_export_refusal.CapsuleSealInvalidError(tmp_path, "seal_removed"))
    assert "the capsule's .seal was removed and no record explains it" in text


def test_the_version_imports_no_command(tmp_path: Path) -> None:
    code, modules = _modules(tmp_path, ["--version"])
    assert code == 0
    assert _commands(modules) == set()


@pytest.mark.parametrize(
    ("args", "env"),
    [
        (["--help"], {}),
        ([], {}),
        (["captur"], {}),
        (["--no-such-option"], {}),
        (["capture"], {"_NOVA_COMPLETE": "complete_bash", "COMP_WORDS": "nova ", "COMP_CWORD": "1"}),
    ],
)
def test_what_shows_or_searches_the_table_loads_all_of_it(
    tmp_path: Path, args: list[str], env: dict[str, str]
) -> None:
    _code, modules = _modules(tmp_path, args, **env)
    assert len(_commands(modules)) > 100


def test_every_registration_names_a_command_that_exists() -> None:
    from novafabric.cli.main import app

    commands = typer.main.get_command(app).commands  # type: ignore[attr-defined]
    assert {"capture", "new-run-id", "seal", "db"} <= set(commands)
    # What main.py adds to a group that another module defines.
    for group, added in {
        "seal": {"init"},
        "eval": {"suite-chain"},
        "cost": {"fairness", "attribute", "rollup", "usage-breakdown"},
        "insurance": {"insurability"},
        "policy": {"capture-level"},
    }.items():
        assert added <= set(commands[group].commands), group


# -- LazyTyper itself -------------------------------------------------------


@pytest.fixture
def table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LazyTyper:
    """Two commands and a group, each in its own module, and one added to the group."""
    for name in ("lz_one", "lz_two", "lz_extra"):
        (tmp_path / f"{name}.py").write_text(f"def cmd():\n    print({name!r})\n")
        monkeypatch.delitem(sys.modules, name, raising=False)
    (tmp_path / "lz_group.py").write_text(
        "import typer\napp = typer.Typer()\n@app.command('own')\ndef own():\n    print('own')\n"
    )
    monkeypatch.delitem(sys.modules, "lz_group", raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    group = lazy("lz_group:app")
    app = LazyTyper(name="t", no_args_is_help=True)

    @app.callback()
    def root() -> None:
        """The root."""

    app.command("one")(lazy("lz_one:cmd"))
    app.command("two")(lazy("lz_two:cmd"))
    group.command("extra")(lazy("lz_extra:cmd"))
    app.add_typer(group, name="group")
    return app


def _loaded() -> set[str]:
    return {m for m in sys.modules if m.startswith("lz_")}


def _run(app: LazyTyper, monkeypatch: pytest.MonkeyPatch, *args: str) -> Any:
    monkeypatch.setattr(sys, "argv", ["t", *args])
    with pytest.raises(SystemExit) as stop:
        app()
    return stop.value.code


def test_a_command_loads_its_module_only(
    table: LazyTyper, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _loaded() == set()
    assert _run(table, monkeypatch, "two") == 0
    assert capsys.readouterr().out == "lz_two\n"
    assert _loaded() == {"lz_two"}


def test_a_group_gets_what_was_added_to_it_after_its_own_commands(
    table: LazyTyper, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(table, monkeypatch, "group", "extra") == 0
    assert capsys.readouterr().out == "lz_extra\n"
    assert _loaded() == {"lz_group", "lz_extra"}
    # Reading the whole table afterwards adds nothing twice.
    (info,) = table.registered_groups
    assert info.typer_instance is not None
    assert [c.name for c in info.typer_instance.registered_commands] == ["own", "extra"]


def test_the_table_reads_as_a_plain_typer_app(table: LazyTyper) -> None:
    @table.command("direct")
    def direct() -> None:
        """Registered with the function itself."""

    assert [c.name for c in table.registered_commands] == ["one", "two", "direct"]
    assert [g.name for g in table.registered_groups] == ["group"]
    table.command("later")(direct)
    assert [c.name for c in table.registered_commands] == ["one", "two", "direct", "later"]


def test_a_command_without_a_name_loads_the_whole_table(
    table: LazyTyper, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Its name comes from the function, so only the function can tell which one was meant."""

    @table.command()
    def by_function_name() -> None:
        print("named by the function")

    assert _run(table, monkeypatch, "by-function-name") == 0
    assert capsys.readouterr().out == "named by the function\n"


def test_a_missing_command_module_is_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    app = LazyTyper()
    app.command("gone")(lazy("lz_no_such_module:cmd"))
    app.command("here")(lazy("json:dumps"))
    with pytest.raises(ModuleNotFoundError, match="lz_no_such_module"):
        _ = app.registered_commands


def test_an_app_without_a_root_callback_keeps_its_command_names(
    table: LazyTyper, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Typer runs an app that holds a single command without that command's name."""
    table.registered_callback = None
    assert _run(table, monkeypatch, "two") == 0
    assert capsys.readouterr().out == "lz_two\n"


def test_the_warm_daemon_imports_what_a_capture_uses_before_it_forks(tmp_path: Path) -> None:
    """Otherwise every forked worker imports it again, which the daemon exists to avoid."""
    probe = (
        "import sys\n"
        "from novafabric.cli.daemon import _warm_up\n"
        "late = {'novafabric.replay._engine', 'novafabric.lineage.store',\n"
        "        'novafabric.trust.novaseal'}\n"
        "assert not late & set(sys.modules)\n"
        "_warm_up()\n"
        "assert late <= set(sys.modules), late - set(sys.modules)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=300, cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(_SRC), "HOME": str(tmp_path)},
    )
    assert done.returncode == 0, done.stderr


def test_the_packages_a_capture_enters_still_export_their_names() -> None:
    probe = (
        "import sys, novafabric.capsule, novafabric.replay\n"
        "assert not {'novafabric.capsule.schema', 'novafabric.replay._engine'} & set(sys.modules)\n"
        "from novafabric.capsule import *\n"
        "from novafabric.replay import *\n"
        "for package in (novafabric.capsule, novafabric.replay):\n"
        "    for name in package.__all__:\n"
        "        assert globals()[name].__name__ == name\n"
        "    assert not hasattr(package, 'no_such_name')\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=300,
        env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(_SRC)},
    )
    assert done.returncode == 0, done.stderr


def test_a_loaded_app_can_still_give_one_command() -> None:
    """The capture daemon has the whole table; a run must not build all of it."""
    import typer.main

    from novafabric.cli.main import app

    assert app.registered_commands  # loads the table
    assert list(typer.main.get_command(app.only("capture")).commands) == ["capture"]
