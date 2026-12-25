"""Surrogates decoded from a manifest or a spec never reach a row or an answer."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from novafabric.registry.runs_cache import ensure_runs_cache, query_runs, upsert_run
from novafabric.spec.validator import SpecValidationError, validate_spec

#: As a double-quoted YAML scalar writes it.
_HALF = '"\\uD800"'
_SPEC = """\
novafabric_spec_version: "1"
asset_type: prompt
name: {name}
version: 1.0.0
description: {description}
tags:
  domain: {tag}
spec:
  template: {template}
"""


def _index() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    return conn


def test_a_row_holds_no_surrogate() -> None:
    conn = _index()
    half = "\udcff"

    upsert_run(conn, {"run_id": "r", "status": half, "command": [half]})

    [row], _ = query_runs(conn, limit=10)
    assert (row["status"], row["command"]) == ("�", ["�"])


def test_a_row_stored_with_an_escaped_surrogate_is_read_without_it() -> None:
    conn = _index()
    conn.execute(
        "INSERT INTO runs_cache (run_id, command_json) VALUES (?, ?)",
        ("r", json.dumps(["\udcff"])),
    )

    [row], _ = query_runs(conn, limit=10)

    assert row["command"] == ["�"]


@pytest.mark.parametrize("field", ["name", "description", "tag", "template"])
def test_a_spec_that_decodes_to_a_surrogate_is_refused(tmp_path: Path, field: str) -> None:
    values = {"name": "a", "description": "d", "tag": "t", "template": "x"}
    values[field] = _HALF
    path = tmp_path / "spec.yaml"
    path.write_text(_SPEC.format(**values))

    with pytest.raises(SpecValidationError, match="not valid Unicode") as refusal:
        validate_spec(path)

    str(refusal.value).encode()


def test_a_surrogate_under_a_very_long_numeric_key_is_refused(tmp_path: Path) -> None:
    """``str()`` of such a key raises, so the refusal does not spell it."""
    values = {"name": "a", "description": "d", "tag": "t", "template": "x"}
    path = tmp_path / "spec.yaml"
    path.write_text(_SPEC.format(**values) + f"? 0x{'f' * 6000}\n: {_HALF}\n")

    with pytest.raises(SpecValidationError, match="not valid Unicode"):
        validate_spec(path)
