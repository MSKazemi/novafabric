"""``nova mcp conformance`` fails a vector that asserts nothing or cannot be read as one."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

LEG = {"direction": "server_to_client", "message": {"id": 1, "method": "x"}}
EXPECT = {"record_count": 0}


def _conformance(tmp_path: Path, vector: Any) -> dict[str, Any]:
    (tmp_path / "v.json").write_text(json.dumps(vector))
    result = runner.invoke(app, ["mcp", "conformance", str(tmp_path), "--json"])
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert report["passed"] == 0
    first: dict[str, Any] = report["results"][0]
    return first


@pytest.mark.parametrize(
    "expect",
    [
        None,
        {},
        {"record_cout": 0},
        {"shared_exchange_id": False},
        {"tasks_extension_present": False},
        {"no_raw_values": []},
    ],
    ids=["absent", "empty", "misspelled", "false-shared", "false-tasks", "no-values"],
)
def test_vector_that_asserts_nothing_fails(
    tmp_path: Path, expect: dict[str, Any] | None
) -> None:
    vector: dict[str, Any] = {"messages": [LEG]}
    if expect is not None:
        vector["expect"] = expect
    assert "asserts nothing" in _conformance(tmp_path, vector)["failures"][0]


@pytest.mark.parametrize(
    "vector",
    [
        [1],
        "text",
        {"messages": 5, "expect": EXPECT},
        {"messages": ["leg"], "expect": EXPECT},
        {"messages": [{"direction": "d"}], "expect": EXPECT},
        {"messages": [{"message": {}}], "expect": EXPECT},
        {"messages": [{"direction": "d", "message": 7}], "expect": EXPECT},
        {"messages": [LEG], "expect": [1]},
        {"messages": [LEG], "expect": {"no_raw_values": 5}},
        {"messages": [LEG], "expect": {"no_raw_values": [5]}},
    ],
    ids=[
        "array", "string", "messages-number", "leg-string", "no-message", "no-direction",
        "message-number", "expect-array", "values-number", "values-item",
    ],
)
def test_malformed_vector_fails(tmp_path: Path, vector: Any) -> None:
    assert "malformed" in _conformance(tmp_path, vector)["failures"][0]


def test_a_folder_with_no_vectors_is_an_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["mcp", "conformance", str(tmp_path)])

    assert result.exit_code == 2, result.output
    assert "no vectors found" in result.output
