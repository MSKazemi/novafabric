"""A file a command names itself, in the working directory, is checked like a named output.

Run from inside a sealed capsule, such a default must not replace a file the seal
covers, and a new file there is said once on stderr.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

from .test_library_exporters_leave_sealed_files import _state, _verify
from .test_no_write_path_overwrites_a_sealed_file import _capture
from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)
from .test_sealed_capsule_writes import _key

runner = CliRunner()

#: command -> (its arguments, the name it chooses)
COMMANDS: dict[str, tuple[list[str], str]] = {
    "completeness": (
        ["evidence", "completeness", "{capsule}", "--key", "{key}"],
        "completeness.intoto.json",
    ),
    "bind": (
        ["evidence", "bind", "{capsule}", "--profile", "gdpr"],
        "criterion-bindings.json",
    ),
    "bind signed": (
        ["evidence", "bind", "{capsule}", "--profile", "gdpr", "--key", "{key}"],
        "criterion-bindings.intoto.json",
    ),
    "attest-replay": (
        ["evidence", "attest-replay", "{capsule}", "--key", "{key}"],
        "reperformance-{run}.intoto.json",
    ),
}


def _args(args: list[str], capsule: Path, key: Path) -> list[str]:
    return [a.format(capsule=capsule, key=key) for a in args]


@pytest.mark.usefixtures("_isolated", "sealing")
@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_a_new_default_file_is_said(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, _ = COMMANDS[name]
    capsule = _capture(tmp_path)
    key = _key(tmp_path)
    monkeypatch.chdir(capsule)

    result = runner.invoke(app, _args(args, capsule, key), terminal_width=400)

    assert result.exit_code == 0, result.output
    assert result.stderr.count("the seal does not cover") == 1, result.stderr
    assert _verify(capsule) == 0


@pytest.mark.usefixtures("_isolated", "sealing")
@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_a_default_name_never_replaces_a_sealed_file(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, default = COMMANDS[name]
    # The capture leaves a file under the default name, so the seal covers it. For
    # attest-replay the name holds the run id, which the capture learns from its
    # capsule directory.
    code = (
        "import os, pathlib; d = pathlib.Path(os.environ['NOVAFABRIC_CAPSULE_DIR']); "
        f"(d / {default!r}.format(run=d.name)).write_text('{{}}')"
    )
    capsule = _capture(tmp_path, code)
    assert (capsule / default.format(run=capsule.name)).is_file()
    key = _key(tmp_path)
    before = _state(capsule)
    monkeypatch.chdir(capsule)

    result = runner.invoke(app, _args(args, capsule, key), terminal_width=400)

    said = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2, result.output
    assert "Nothing was written" in said, result.output
    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("_isolated", "sealing")
def test_suggest_register_does_not_draft_into_a_sealed_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit ``--output-dir`` there is refused, so the default directory is too."""
    record = json.dumps({"request": {"model": "some-model-1"}, "provider": "openai"})
    code = (
        "import os, pathlib; "
        "pathlib.Path(os.environ['NOVAFABRIC_CAPSULE_DIR'], 'model-calls.jsonl')"
        f".write_text({record + chr(10)!r})"
    )
    capsule = _capture(tmp_path, code)
    before = _state(capsule)
    monkeypatch.chdir(capsule)

    result = runner.invoke(
        app, ["suggest-register", str(capsule), "--draft-only"], terminal_width=400
    )

    said = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2, result.output
    assert "Nothing was written" in said, result.output
    assert _state(capsule) == before and _verify(capsule) == 0
