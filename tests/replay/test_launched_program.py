"""Which launched programs a mocked replay counts as observable Python."""

from __future__ import annotations

import builtins
import os
import sys
from pathlib import Path
from typing import Any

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


# A confined replay passes what its command may read: nothing else is looked into.


def test_a_program_outside_what_may_be_read_gets_one_answer_and_is_not_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    inside.mkdir()
    outside.mkdir()
    program = outside / "tool"
    opened: list[str] = []
    real_open = builtins.open

    def spy(path: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)
    answers = []
    for content in (b"#!/bin/sh\n", b"\x7fELF", b"pin=4821\n", None):
        program.unlink(missing_ok=True)
        if content is not None:
            program.write_bytes(content)
        opened.clear()
        answers.append(launched_program_problem(
            [str(program)], cwd=inside, path="", readable=[inside]
        ))
        assert str(program) not in opened

    assert set(answers) == {"the launched program 'tool' could not be read"}


@pytest.mark.parametrize("command", [
    ["./link"],                     # a link inside that leads outside
    ["../outside/python3"],
    ["./script"],                   # a script inside naming an interpreter outside
])
def test_nothing_leads_out_of_what_may_be_read(tmp_path: Path, command: list[str]) -> None:
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    inside.mkdir()
    outside.mkdir()
    (outside / "python3").symlink_to(os.path.realpath(sys.executable))
    (inside / "link").symlink_to(outside / "python3")
    _script(inside, "script", f"#!{outside / 'python3'}")

    assert launched_program_problem(command, cwd=inside, path="", readable=[inside])


def test_a_python_inside_what_may_be_read_is_still_observable(tmp_path: Path) -> None:
    real = Path(os.path.realpath(sys.executable))
    readable = [tmp_path, real.parent]
    (tmp_path / "python3").symlink_to(real)

    for command in (["python3"], [str(real)]):
        assert launched_program_problem(
            command, cwd=tmp_path, path=str(tmp_path), readable=readable
        ) is None
