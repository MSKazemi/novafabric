"""Bad input to ``nova classify`` and ``nova eval offline`` is exit 2, never a traceback.

Exit 1 of ``nova classify`` means "prohibited tier", so an unhandled error (also
exit 1) read as a verdict about the system.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _refused(*args: str) -> str:
    result = runner.invoke(app, list(args), env={"COLUMNS": "300"})
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == 2, result.output
    return result.output


def _file(path: Path, content: str | bytes) -> str:
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return str(path)


def _capsule(tmp_path: Path, tool_calls: str | None = None) -> str:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: r1\n")
    if tool_calls is not None:
        (capsule / "tool-calls.jsonl").write_text(tool_calls)
    return str(capsule)


@pytest.mark.parametrize("content", ["a: [", "name: 2020-13-45\n", b"\xff\xfe\xff"])
def test_classify_run_unreadable_input(tmp_path: Path, content: str | bytes) -> None:
    _refused("classify", "run", "--input", _file(tmp_path / "s.yaml", content))


def test_classify_run_input_is_a_directory(tmp_path: Path) -> None:
    _refused("classify", "run", "--input", str(tmp_path))


def test_classify_run_unknown_role_flag() -> None:
    output = _refused(
        "classify", "run", "--name", "a", "--domain", "b", "--context", "c", "--role", "x"
    )
    assert "operator_role" in output


@pytest.mark.parametrize("content", ["a: [", "asset: x\n", "asset: [1]\n"])
def test_classify_from_capsule_bad_manifest(tmp_path: Path, content: str) -> None:
    _file(tmp_path / "capsule.yaml", content)
    _refused("classify", "from-capsule", str(tmp_path))


@pytest.mark.parametrize(
    "content", [None, "{", b"\xff", "[1]", "3", '{"type": 3}'], ids=repr
)
def test_eval_offline_bad_schema(tmp_path: Path, content: str | bytes | None) -> None:
    path = tmp_path / "schema.json"
    if content is not None:
        _file(path, content)
    capsule = _capsule(tmp_path, '{"output": 1}\n')
    _refused(
        "eval", "offline", "--capsule", capsule, "--check", "contract", "--schema", str(path)
    )


@pytest.mark.parametrize(
    "content",
    [
        None,
        "a: [",
        b"\xff\xfe\xff",
        "transform: 3\ninvariant: equal\n",
        "transform: [[1]]\ninvariant: equal\n",
        "transform: lower\ninvariant: equal\ntolerance: x\n",
    ],
    ids=repr,
)
def test_eval_offline_bad_spec(tmp_path: Path, content: str | bytes | None) -> None:
    path = tmp_path / "spec.yaml"
    if content is not None:
        _file(path, content)
    capsule = _capsule(tmp_path)
    _refused(
        "eval", "offline", "--capsule", capsule, "--check", "metamorphic", "--spec", str(path)
    )


@pytest.mark.parametrize("line", ["{bad\n", "[1]\n"])
def test_eval_offline_corrupt_record_stream(tmp_path: Path, line: str) -> None:
    capsule = _capsule(tmp_path, line)
    output = _refused(
        "eval", "offline", "--capsule", capsule, "--check", "coverage", "--declared-tools", "a"
    )
    assert "tool-calls.jsonl" in output
