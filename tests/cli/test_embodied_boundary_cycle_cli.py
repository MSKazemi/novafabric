"""``nova embodied`` exits 2 on a block it cannot walk for raw payloads (A70).

An ``extra="allow"`` field holding a YAML self-alias (``loop: &a [*a]``) or
nesting deeper than 64 levels cannot be checked, so the exit-code contract's answer
is ``2`` ("nothing could be checked"), not ``1`` (a defect finding) and never a
traceback. A self-alias is refused when the manifest is loaded.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "embodied"
_PLACEHOLDER = "LOOP-PLACEHOLDER-A70"

runner = CliRunner()


def _fixture(name: str) -> dict[str, Any]:
    raw: dict[str, Any] = json.loads((FIXTURES / name).read_text())
    raw.pop("_comment", None)
    return raw


def _capsule(tmp_path: Path, embodied: dict[str, Any], *, cyclic: bool) -> Path:
    capsule_dir = tmp_path / "run-1"
    capsule_dir.mkdir()
    manifest = {"run_id": "run-1", "status": "success", "facets": {"embodied": embodied}}
    text = yaml.safe_dump(manifest, sort_keys=False)
    if cyclic:
        assert text.count(f"loop: {_PLACEHOLDER}") == 1
        text = text.replace(f"loop: {_PLACEHOLDER}", "loop: &a [*a]")
    (capsule_dir / "capsule.yaml").write_text(text, encoding="utf-8")
    return capsule_dir


def _deep(levels: int) -> list[Any]:
    value: list[Any] = []
    for _ in range(levels):
        value = [value]
    return value


# (command, fixture, block key, block is a list of items)
CASES = [
    (("odd", "show"), "valid-odd-trajectory-facet.json", "odd", False),
    (("trajectory", "verify"), "valid-odd-trajectory-facet.json", "trajectory", True),
    (("sim2real", "show"), "valid-p3-sim2real-teleop-timing-facet.json", "sim2real", False),
    (("teleop", "list"), "valid-p3-sim2real-teleop-timing-facet.json", "teleop", True),
    (("timing", "show"), "valid-p3-sim2real-teleop-timing-facet.json", "timing", True),
]


def _with_extra(fixture: str, key: str, is_list: bool, value: Any) -> dict[str, Any]:
    embodied = _fixture(fixture)
    target = embodied[key][0] if is_list else embodied[key]
    target["loop"] = value
    return embodied


def _run(*args: str) -> Any:
    return runner.invoke(app, ["embodied", *args])


def _flat(text: str) -> str:
    """Rich wraps long stderr lines; compare on single-spaced text."""
    return " ".join(text.split())


def test_the_cyclic_capsule_really_loads_with_a_cycle(tmp_path: Path) -> None:
    """Guard the premise: the written manifest holds a self-containing list."""
    embodied = _with_extra("valid-odd-trajectory-facet.json", "odd", False, _PLACEHOLDER)
    capsule = _capsule(tmp_path, embodied, cyclic=True)
    loaded = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    loop = loaded["facets"]["embodied"]["odd"]["loop"]
    assert loop[0] is loop


@pytest.mark.parametrize(("command", "fixture", "key", "is_list"), CASES)
def test_valid_fixture_still_exits_zero(
    tmp_path: Path, command: tuple[str, str], fixture: str, key: str, is_list: bool
) -> None:
    """Control: the same block without the cycle is accepted."""
    embodied = _with_extra(fixture, key, is_list, ["sha256:1"])
    capsule = _capsule(tmp_path, embodied, cyclic=False)
    result = _run(*command, "--capsule", str(capsule))
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(("command", "fixture", "key", "is_list"), CASES)
def test_a_self_alias_exits_two_without_a_traceback(
    tmp_path: Path, command: tuple[str, str], fixture: str, key: str, is_list: bool
) -> None:
    embodied = _with_extra(fixture, key, is_list, _PLACEHOLDER)
    capsule = _capsule(tmp_path, embodied, cyclic=True)
    result = _run(*command, "--capsule", str(capsule))
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert "contains itself" in _flat(result.output)


@pytest.mark.parametrize(("command", "fixture", "key", "is_list"), CASES)
def test_a_self_alias_under_json_exits_two_with_the_named_error(
    tmp_path: Path, command: tuple[str, str], fixture: str, key: str, is_list: bool
) -> None:
    embodied = _with_extra(fixture, key, is_list, _PLACEHOLDER)
    capsule = _capsule(tmp_path, embodied, cyclic=True)
    result = _run(*command, "--capsule", str(capsule), "--json")
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"] == "YamlLimitError"


def test_nesting_past_the_limit_exits_two(tmp_path: Path) -> None:
    embodied = _with_extra("valid-odd-trajectory-facet.json", "odd", False, _deep(70))
    capsule = _capsule(tmp_path, embodied, cyclic=False)
    result = _run("odd", "show", "--capsule", str(capsule))
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "64 levels" in _flat(result.output)


def test_nesting_past_the_file_limit_under_json_has_the_same_error_name(tmp_path: Path) -> None:
    embodied = _with_extra("valid-odd-trajectory-facet.json", "odd", False, _deep(120))
    capsule = _capsule(tmp_path, embodied, cyclic=False)
    result = _run("odd", "show", "--capsule", str(capsule), "--json")
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["error"] == "YamlLimitError"


def test_nesting_within_the_limit_still_exits_zero(tmp_path: Path) -> None:
    embodied = _with_extra("valid-odd-trajectory-facet.json", "odd", False, _deep(10))
    capsule = _capsule(tmp_path, embodied, cyclic=False)
    result = _run("odd", "show", "--capsule", str(capsule))
    assert result.exit_code == 0, result.output


def test_a_raw_payload_is_still_a_defect_exit_one(tmp_path: Path) -> None:
    """Control: a real payload keeps its exit-1 defect finding."""
    embodied = _with_extra("valid-odd-trajectory-facet.json", "odd", False, "x")
    embodied["odd"]["frame_bytes"] = embodied["odd"].pop("loop")
    capsule = _capsule(tmp_path, embodied, cyclic=False)
    result = _run("odd", "show", "--capsule", str(capsule))
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
