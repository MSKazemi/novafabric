"""Shared expectations on a replay's ``fidelity`` block (ADR-0321)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from novafabric.capture.file_effects import display_path
from novafabric.replay._fidelity import REQUIRED_CHECKS
from novafabric.replay._result_content import FILE_PATH_DOMAIN, ResultContent


def assert_only_a_served_tools_file_is_uncompared(
    fidelity: dict[str, Any], written: Path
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
    assert "served tool result" in files["note"], files
    # The path as the file-effects record holds it, relative to the run's directories.
    recorded = display_path(str(written.resolve()), cwd=Path.cwd(), home=Path.home())
    if not files.get("content_withheld"):
        assert recorded in files["note"], files
        return
    # The default: the name is withheld, its digest under the installation key is not.
    (only,) = files["uncompared"]
    digest, _ = ResultContent(keep=False).digest(recorded, FILE_PATH_DOMAIN)
    assert only["path_digest"] == digest, files
