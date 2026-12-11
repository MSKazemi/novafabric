# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""A malformed env.lock is reported, never a traceback and never read as matching.

``EnvironmentResolver`` used ``env_lock.get("python", {}).get("version", "")``:
``python: null``, ``python: 3.12`` or a top-level list raised AttributeError, and
``version: 3.12`` (a YAML float) raised on ``.split`` -- out of every
``nova replay`` mode, because the check runs before the mode is chosen.
"""

from __future__ import annotations

import json
import platform
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.replay._env_check import EnvironmentResolver


def _fields(env_lock: Any) -> dict[str, dict[str, str]]:
    return {w.field: w.as_dict() for w in EnvironmentResolver().check(env_lock)}


def test_well_formed_matching_lock_has_no_warning() -> None:
    lock = {
        "python": {
            "version": platform.python_version(),
            "interpreter": "cpython" if platform.python_implementation() == "CPython" else "pypy3",
        },
    }
    assert _fields(lock) == {}


def test_well_formed_changed_version_is_still_reported() -> None:
    warnings = _fields({"python": {"version": "2.7.18"}})
    assert warnings["python.version"]["recorded"] == "2.7.18"
    assert warnings["python.version"]["severity"] == "major"


@pytest.mark.parametrize("lock", [{}, {"python": None, "host": None}, {"python": {"version": None}}])
def test_absent_or_null_fields_are_not_compared(lock: dict[str, Any]) -> None:
    assert _fields(lock) == {}


@pytest.mark.parametrize("bad", [3.12, "3.12", ["3", "12"], True])
def test_non_mapping_section_is_reported_not_raised(bad: Any) -> None:
    warnings = _fields({"python": bad, "host": bad})
    assert set(warnings) == {"python", "host"}
    for field in ("python", "host"):
        assert warnings[field]["severity"] == "major"
        assert "could not be compared" in warnings[field]["message"]
        assert warnings[field]["recorded"] == f"<{type(bad).__name__}>"


def test_float_version_is_reported_not_raised() -> None:
    # YAML reads an unquoted `version: 3.12` as the float 3.12.
    warnings = _fields(yaml.safe_load("python:\n  version: 3.12\nhost:\n  os: 7\n"))
    assert set(warnings) == {"python.version", "host.os"}
    assert warnings["python.version"]["recorded"] == "<float>"
    assert warnings["host.os"]["recorded"] == "<int>"


@pytest.mark.parametrize("bad", [["a", "b"], "just text", 42])
def test_non_mapping_env_lock_is_one_warning(bad: Any) -> None:
    warnings = _fields(bad)
    assert list(warnings) == ["env.lock"]
    assert warnings["env.lock"]["severity"] == "major"


def test_value_never_appears_in_the_message() -> None:
    marker = "[/secret-ish-value]"
    warnings = _fields({"python": {"version": [marker]}})
    assert marker not in warnings["python.version"]["message"]
    assert marker not in warnings["python.version"]["recorded"]


def test_cli_replay_with_malformed_env_lock_exits_cleanly(tmp_path: Path) -> None:
    from novafabric.cli.main import app

    capsule = tmp_path / "run-envlock-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.dump({"run_id": "run-envlock-1"}))
    (capsule / "model-calls.jsonl").write_text(json.dumps({"model": "m"}) + "\n")
    (capsule / "tool-calls.jsonl").write_text("")
    (capsule / "env.lock").write_text("python: 3.12\n")
    result = CliRunner().invoke(
        app,
        ["replay", str(capsule), "--mode", "forensic", "--output-dir", str(tmp_path / "out")],
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), (
        result.exception
    )
    assert result.exit_code == 0, result.output
    assert "env.lock python is not a mapping" in result.output
