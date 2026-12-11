"""``nova passport``: a present ref must be a real string, and document text is not markup.

``issue`` used to stringify every ``present`` ref, so ``{"identity": null}`` became the ref
``"None"`` (and ``3`` became ``"3"``): the component counted as present on no evidence. Any
non-string or blank ref is now malformed input (exit 2). Separately, ``agent_ref`` and refs
were printed into Rich markup unescaped, so ``[/x]`` crashed the render and
``[link=...]`` was swallowed as a style tag; both now print literally.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_ALL = ("identity", "lineage", "aibom", "card", "package", "delegation")


def _write(tmp_path: Path, name: str, obj: object) -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(obj))
    return p


def _issue(tmp_path: Path, doc: object, *extra: str) -> Result:
    return runner.invoke(app, ["passport", "issue", str(_write(tmp_path, "refs.json", doc)), *extra])


@pytest.mark.parametrize("bad_ref", [None, 3, 1.5, True, ["sha256:x"], {"d": "x"}, "", "   "])
@pytest.mark.parametrize("json_out", [False, True])
def test_a_non_string_or_blank_ref_exits_2_and_is_never_present(
    tmp_path: Path, bad_ref: object, json_out: bool
) -> None:
    extra = ("--json",) if json_out else ()
    result = _issue(tmp_path, {"agent_ref": "agent@v1", "present": {"identity": bad_ref}}, *extra)
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    # Nothing was rendered or emitted: the component was never counted present.
    assert result.stdout == ""
    assert "identity" in result.stderr


def test_a_null_ref_beside_valid_ones_still_exits_2(tmp_path: Path) -> None:
    present: dict[str, object] = {n: f"sha256:{n}" for n in _ALL}
    present["delegation"] = None  # would have read as ref "None" -> green
    result = _issue(tmp_path, {"agent_ref": "agent@v1", "present": present}, "--json")
    assert result.exit_code == 2, result.output
    assert "green" not in result.stdout
    assert "delegation" in result.stderr


def test_the_error_names_a_markup_like_component_literally(tmp_path: Path) -> None:
    result = _issue(tmp_path, {"agent_ref": "agent@v1", "present": {"[/x]": None}})
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "[/x]" in result.stderr


@pytest.mark.parametrize("agent_ref", ["[/x]", "[link=http://e]x", "[bold]agent[/bold]"])
def test_issue_prints_a_markup_like_agent_ref_literally(tmp_path: Path, agent_ref: str) -> None:
    result = _issue(tmp_path, {"agent_ref": agent_ref, "present": {"identity": "sha256:i"}})
    assert result.exit_code == 0, result.output
    assert f"agent: {agent_ref}" in result.stdout


@pytest.mark.parametrize("ref", ["[/x]", "[link=http://e]x"])
def test_issue_prints_a_markup_like_ref_literally(tmp_path: Path, ref: str) -> None:
    result = _issue(tmp_path, {"agent_ref": "agent@v1", "present": {"identity": ref}})
    assert result.exit_code == 0, result.output
    assert ref in result.stdout


def test_verify_prints_markup_like_agent_ref_and_ref_literally(tmp_path: Path) -> None:
    doc = {
        "agent_ref": "[link=http://e]x",
        "components": [{"name": "identity", "state": "present", "ref": "[/x]"}],
        "status": "amber",
    }
    result = runner.invoke(app, ["passport", "verify", str(_write(tmp_path, "p.json", doc))])
    assert result.exit_code == 0, result.output
    assert "agent: [link=http://e]x" in result.stdout
    assert "[/x]" in result.stdout


def test_a_valid_passport_is_unchanged(tmp_path: Path) -> None:
    result = _issue(
        tmp_path,
        {"agent_ref": "agent@v1", "present": {n: f"sha256:{n}" for n in _ALL}},
        "--json",
    )
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["status"] == "green"
    assert {c["name"]: c["ref"] for c in doc["components"]} == {n: f"sha256:{n}" for n in _ALL}
    rendered = _issue(tmp_path, {"agent_ref": "agent@v1", "present": {"identity": "sha256:i"}})
    assert rendered.exit_code == 0, rendered.output
    assert "agent: agent@v1" in rendered.stdout
    assert "status: (amber)" in rendered.stdout
    assert "sha256:i" in rendered.stdout
