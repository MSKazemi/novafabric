"""Which launched programs a mocked replay counts as observable Python."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from novafabric.replay._launched_program import launched_program_problem


def _problem(command: list[str], cwd: Path, path: str | None = None) -> str | None:
    return launched_program_problem(
        command, cwd=cwd, path=os.environ.get("PATH") if path is None else path
    )


def _script(directory: Path, name: str, first_line: str) -> Path:
    script = directory / name
    script.write_text(f"{first_line}\nprint('x')\n")
    script.chmod(0o755)
    return script


@pytest.mark.parametrize("options", [
    ["x.py"],
    ["-u", "-B", "x.py"],
    ["-X", "importtime", "x.py"],
    ["-Ximporttime", "-W", "ignore", "x.py"],
    ["-c", "print(1)", "-I"],          # -I belongs to the code, not the interpreter
    ["-m", "pkg", "-E"],
    ["x.py", "-S"],
    ["-", "-I"],
])
def test_a_python_interpreter_is_observable(tmp_path: Path, options: list[str]) -> None:
    assert _problem([sys.executable, *options], tmp_path) is None


@pytest.mark.parametrize("options,flag", [
    (["-I", "x.py"], "-I"),
    (["-E", "x.py"], "-E"),
    (["-S", "x.py"], "-S"),
    (["-uI", "x.py"], "-I"),
    (["-X", "utf8", "-E", "x.py"], "-E"),
])
def test_an_isolating_flag_is_not_observable(
    tmp_path: Path, options: list[str], flag: str
) -> None:
    problem = _problem([sys.executable, *options], tmp_path)
    assert problem is not None and flag in problem


def test_python_is_found_on_path_and_relative_to_the_working_directory(tmp_path: Path) -> None:
    (tmp_path / "python3").symlink_to(os.path.realpath(sys.executable))
    assert _problem(["python3"], tmp_path, str(tmp_path)) is None
    assert _problem(["./python3"], tmp_path, "") is None


@pytest.mark.parametrize("first_line", [
    f"#!{sys.executable}",
    f"#! {sys.executable} -u",
    "#!/usr/bin/env python-here",
])
def test_a_python_script_is_observable(tmp_path: Path, first_line: str) -> None:
    (tmp_path / "python-here").symlink_to(os.path.realpath(sys.executable))
    first_line = first_line.replace("python-here", "python3")
    (tmp_path / "python3").symlink_to(os.path.realpath(sys.executable))
    script = _script(tmp_path, "tool", first_line)
    assert _problem([str(script)], tmp_path, str(tmp_path)) is None


@pytest.mark.parametrize("first_line", [
    "#!/bin/sh",
    "#!/usr/bin/env bash",
    f"#!{sys.executable} -I",
    "no interpreter line",
])
def test_other_scripts_are_not_observable(tmp_path: Path, first_line: str) -> None:
    script = _script(tmp_path, "tool", first_line)
    assert _problem([str(script)], tmp_path) is not None


def test_a_shell_shim_named_python_is_not_python(tmp_path: Path) -> None:
    """A version manager's shim does its own work before it ``exec``s Python."""
    _script(tmp_path, "python", "#!/bin/sh")
    assert _problem(["python", "x.py"], tmp_path, str(tmp_path)) is not None


@pytest.mark.parametrize("command", [[], ["sh", "-c", "true"], ["env", "python3"], ["nope"]])
def test_anything_else_is_not_observable(tmp_path: Path, command: list[str]) -> None:
    assert _problem(command, tmp_path) is not None


def test_the_reason_names_no_argument(tmp_path: Path) -> None:
    problem = _problem(["sh", "-c", "TOKEN=hunter2 python x.py"], tmp_path)
    assert problem is not None and "hunter2" not in problem


@pytest.mark.parametrize("arguments,flag", [
    ("-S python3 -I", "-I"),
    ("-S python3 -E", "-E"),
])
def test_an_isolating_flag_after_env_is_not_observable(
    tmp_path: Path, arguments: str, flag: str
) -> None:
    (tmp_path / "python3").symlink_to(os.path.realpath(sys.executable))
    script = _script(tmp_path, "tool", f"#!/usr/bin/env {arguments}")
    problem = _problem([str(script)], tmp_path, str(tmp_path))
    assert problem is not None and flag in problem


def _trampoline(directory: Path, exec_line: str, closing: str = "' '''") -> Path:
    return _script(directory, "tool", f"#!/bin/sh\n{exec_line}\n{closing}")


@pytest.mark.parametrize("quote", ['"', "", "'"])
def test_the_sh_trampoline_of_pip_and_uv_is_observable(tmp_path: Path, quote: str) -> None:
    exec_line = f"""'''exec' {quote}{sys.executable}{quote} "$0" "$@\""""
    script = _trampoline(tmp_path, exec_line)
    assert _problem([str(script)], tmp_path) is None


def test_the_trampoline_is_read_past_a_long_interpreter_path(tmp_path: Path) -> None:
    deep = tmp_path.joinpath(*["d" * 200] * 4)
    deep.mkdir(parents=True)
    (deep / "python3").symlink_to(os.path.realpath(sys.executable))
    script = _trampoline(tmp_path, f"""'''exec' "{deep / 'python3'}" "$0" "$@\"""")
    assert _problem([str(script)], tmp_path) is None


@pytest.mark.parametrize("exec_line,closing", [
    ('echo hi; exec PY "$0" "$@"', "' '''"),              # sh does work of its own
    ("""'''exec' PY -I "$0" "$@\"""", "' '''"),            # an option is not the form
    ("""'''exec' /bin/sh "$0" "$@\"""", "' '''"),          # not Python
    ("""'''exec' PY "$0" "$@"; true""", "' '''"),
    ("""'''exec' "$(which python)" "$0" "$@\"""", "' '''"),
    ("""'''exec' PY "$0" "$@\"""", "echo more"),
])
def test_other_sh_scripts_are_still_not_observable(
    tmp_path: Path, exec_line: str, closing: str
) -> None:
    script = _trampoline(tmp_path, exec_line.replace("PY", sys.executable), closing)
    assert _problem([str(script)], tmp_path) is not None
