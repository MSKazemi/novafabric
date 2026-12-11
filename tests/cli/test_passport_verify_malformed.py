"""``nova passport verify`` on a malformed component list exits 2, never a traceback.

The CLI reference promises exit 2 for malformed input. An unknown component name, a component
listed twice as present and opaque, or a blank present ref used to reach ``build_passport``
inside ``verify`` and escape as an uncaught ``ValueError``; a present component with no ref, or
a duplicate, was silently dropped or last-wins before the status was re-derived.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _verify(tmp_path: Path, components: list[dict[str, object]], status: str) -> Result:
    doc = {"agent_ref": "agent@v1", "components": components, "status": status}
    path = tmp_path / "passport.json"
    path.write_text(json.dumps(doc))
    return runner.invoke(app, ["passport", "verify", str(path)])


@pytest.mark.parametrize(
    "components",
    [
        [{"name": "not_a_component", "state": "present", "ref": "sha256:x"}],
        [
            {"name": "identity", "state": "present", "ref": "sha256:i"},
            {"name": "identity", "state": "opaque"},
        ],
        [{"name": "identity", "state": "present", "ref": "   "}],
        [{"name": "identity", "state": "present"}],
        [{"name": "identity", "state": "absent", "ref": "sha256:i"}],
    ],
)
def test_a_malformed_component_list_exits_2_without_a_traceback(
    tmp_path: Path, components: list[dict[str, object]]
) -> None:
    result = _verify(tmp_path, components, status="red")
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)


def test_a_well_formed_document_still_verifies(tmp_path: Path) -> None:
    components = [
        {"name": "identity", "state": "present", "ref": "sha256:i"},
        {"name": "lineage", "state": "opaque"},
        {"name": "aibom", "state": "absent"},
    ]
    result = _verify(tmp_path, components, status="amber")
    assert result.exit_code == 0, result.output


def test_a_well_formed_document_with_a_wrong_status_is_still_a_mismatch(tmp_path: Path) -> None:
    components = [{"name": "identity", "state": "present", "ref": "sha256:i"}]
    result = _verify(tmp_path, components, status="green")
    assert result.exit_code == 3, result.output
