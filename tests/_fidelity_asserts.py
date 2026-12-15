"""Shared expectations on a replay's ``fidelity`` block (ADR-0321)."""

from __future__ import annotations

from typing import Any

from novafabric.replay._fidelity import REQUIRED_CHECKS


def assert_only_a_served_tools_file_is_uncompared(
    fidelity: dict[str, Any], written: str = "side.log"
) -> None:
    """A replay that served a tool which, at capture, wrote *written*: the tool does
    not run, so that one file is not compared and the verdict is ``not_compared`` --
    and nothing else differs or is missing."""
    assert fidelity["verdict"] == "not_compared", fidelity
    checks = {c["name"]: c for c in fidelity["checks"]}
    assert [
        n for n, c in checks.items() if c["equal"] is False and not c.get("advisory")
    ] == [], fidelity
    for name in set(REQUIRED_CHECKS) - {"file_effects"}:
        assert checks[name]["equal"] is True, checks[name]
    files = checks["file_effects"]
    assert (files["equal"], files["finding"], files["uncompared_files"]) == (
        None, "not_observed", 1,
    ), files
    assert written in files["note"] and "served tool result" in files["note"], files
