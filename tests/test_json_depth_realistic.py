"""Realistic Agent Cards and dashboard documents stay accepted under the nesting limit.

The boundary tests use synthetic towers of brackets. These use the shapes people
write: an A2A card whose skills carry JSON Schemas, and a dashboard of widgets.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric._json_depth import MAX_JSON_NESTING
from novafabric.cli.main import app
from novafabric.dashboards import DashboardStore, apply_path


def _depth(value: Any) -> int:
    if isinstance(value, dict):
        return 1 + max((_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_depth(v) for v in value), default=0)
    return 0


def _nested_schema(objects: int) -> dict[str, Any]:
    """A JSON Schema of *objects* objects inside one another, two levels each."""
    schema: dict[str, Any] = {"type": "string"}
    for i in range(objects):
        schema = {"type": "object", "properties": {f"field_{i}": schema}, "required": [f"field_{i}"]}
    return schema


def _card(input_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "Invoice reconciliation agent",
        "description": "Matches invoices to purchase orders.",
        "version": "2.4.1",
        "url": "https://agents.example.com/invoices",
        "provider": {"organization": "Example Org", "url": "https://example.com"},
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "extensions": [
                {"uri": "https://example.com/ext/audit/v1", "params": {"retention": {"days": 90}}}
            ],
        },
        "securitySchemes": {
            "oauth": {
                "type": "oauth2",
                "flows": {
                    "clientCredentials": {
                        "tokenUrl": "https://auth.example.com/token",
                        "scopes": {"invoices.read": "Read invoices"},
                    }
                },
            }
        },
        "security": [{"oauth": ["invoices.read"]}],
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [
            {
                "id": "match",
                "name": "Match invoice",
                "tags": ["finance"],
                "examples": ["Match invoice 4411"],
                "inputSchema": input_schema,
            }
        ],
    }


@pytest.mark.parametrize("schema_objects", [3, 40], ids=["ordinary", "very-nested-schema"])
def test_a_realistic_agent_card_is_captured_and_verified(
    schema_objects: int, tmp_path: Path
) -> None:
    card = _card(_nested_schema(schema_objects))
    assert _depth(card) < MAX_JSON_NESTING // 4
    card_file = tmp_path / "agent-card.json"
    card_file.write_text(json.dumps(card))
    facet_file = tmp_path / "facet.json"
    runner = CliRunner()

    captured = runner.invoke(
        app, ["a2a-card", "capture", "--card", str(card_file), "--out", str(facet_file)]
    )
    assert captured.exit_code == 0, captured.output
    assert json.loads(facet_file.read_text())["card"] == card

    verified = runner.invoke(app, ["a2a-card", "verify", "--facet", str(facet_file)])
    assert verified.exit_code == 0, verified.output


def test_a_realistic_dashboard_applies_and_is_listed(tmp_path: Path) -> None:
    widgets = [
        {
            "$novafabricWidget": True,
            "version": 1,
            "id": f"runs-by-status-{i}",
            "title": "Runs per day by status",
            "description": "Seven days of runs.",
            "query": {"select": ["count()"], "group_by": ["status"], "since": "7d"},
            "presentation": {"chart": "bar", "unit": "runs"},
        }
        for i in range(12)
    ]
    dashboard = {
        "$novafabricDashboard": True,
        "version": 1,
        "id": "ops",
        "title": "Operations",
        "widgets": [
            {"widget": w["id"], "position": {"x": 6 * (i % 2), "y": 4 * (i // 2), "w": 6, "h": 4}}
            for i, w in enumerate(widgets)
        ],
    }
    assert max(_depth(d) for d in [dashboard, *widgets]) < 8
    source = tmp_path / "source"
    source.mkdir()
    for widget in widgets:
        (source / f"{widget['id']}.widget.json").write_text(json.dumps(widget))
    (source / "ops.dashboard.json").write_text(json.dumps(dashboard))
    store = DashboardStore(root=tmp_path / "store")

    rows = apply_path(source, store)

    assert len(rows) == 13
    loaded_widgets, loaded_dashboards, problems = store.scan()
    assert (len(loaded_widgets), len(loaded_dashboards), problems) == (12, 1, [])
