"""The generated dashboard types must match the committed OpenAPI document.

That document is held to the server by ``test_openapi_dashboard_contract.py``, and the
declared filter models to the real answers by ``test_filter_bar_router.py``.
"""

from __future__ import annotations

import copy
import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "gen_dashboard_types.py"
API_TS = ROOT / "ui" / "dashboard" / "src" / "lib" / "api.ts"


def _generator() -> Any:
    spec = importlib.util.spec_from_file_location("gen_dashboard_types", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _document() -> dict[str, Any]:
    text = (ROOT / "api" / "openapi-dashboard.yaml").read_text(encoding="utf-8")
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def test_dashboard_types_are_not_stale() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_changed_schema_changes_the_types() -> None:
    generator, document = _generator(), _document()
    current = generator.render(document)
    for schema, change in (
        ("FilterRunsResponse", {"properties": {"matched": {"type": "string"}}}),
        ("FilterRunsResponse", {"properties": {"added": {"type": "string"}}}),
        ("FilterSuggestResponse", {"required": []}),
        ("Scope", {"enum": ["node", "root", "tree", "forest"]}),
    ):
        changed = copy.deepcopy(document)
        target = changed["components"]["schemas"][schema]
        for key, value in change.items():
            target[key] = {**target[key], **value} if isinstance(value, dict) else value
        assert generator.render(changed) != current, (schema, change)


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "#/components/schemas/HoldCreatedResponse"},
        {"anyOf": [{"type": "string"}, {"type": "null"}]},
        {"type": "integer", "enum": [1, 2]},
    ],
)
def test_what_the_generator_cannot_express_is_an_error(schema: dict[str, Any]) -> None:
    generator = _generator()
    with pytest.raises(generator.UnsupportedSchema):
        generator.ts_type(schema)


def test_the_filter_types_are_not_written_by_hand() -> None:
    """Only ``items`` may be restated: the server declares run summaries loosely."""
    source = API_TS.read_text(encoding="utf-8")
    assert "export type FilterParseResult = FilterParseResponse;" in source
    assert "export type FilterSuggestResult = FilterSuggestResponse;" in source
    start = source.index("export interface FilterRunsResult extends Omit<FilterRunsResponse, 'items'>")
    body = source[start : source.index("\n}", start)].splitlines()[1:]
    assert [line.strip() for line in body] == ["items: RunSummary[];"]


def test_the_version_answer_is_typed_from_the_api_file() -> None:
    generator, document = _generator(), _document()
    changed = copy.deepcopy(document)
    changed["components"]["schemas"]["VersionContractResponse"]["properties"]["added"] = {
        "type": "string"
    }
    assert generator.render(changed) != generator.render(document)
    source = API_TS.read_text(encoding="utf-8")
    assert "export type ServerVersionInfo = VersionContractResponse;" in source
    assert "export type ServerAccess = VersionAccess;" in source
