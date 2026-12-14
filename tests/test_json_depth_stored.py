"""What happens to a too-deep document that is already stored, or handed to the API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric._json_depth import MAX_JSON_NESTING, NestingTooDeepError, loads_bounded
from novafabric.a2a.card import A2ACardError, build_facet
from novafabric.cli.dashboard import dashboard_app
from novafabric.dashboards import DashboardStore
from novafabric.dashboards._models import WidgetValidationError, load_widget


def _nested(levels: int) -> Any:
    value: Any = []
    for _ in range(levels - 1):
        value = [value]
    return value


def _widget(widget_id: str, depth: int = 2) -> dict[str, Any]:
    """A widget document exactly *depth* levels deep."""
    presentation: dict[str, Any] = {"chart": "bar"}
    if depth > 2:
        presentation["future"] = _nested(depth - 2)
    return {
        "$novafabricWidget": True,
        "version": 1,
        "id": widget_id,
        "title": widget_id,
        "query": {"select": ["count()"], "group_by": ["status"], "since": "3650d"},
        "presentation": presentation,
    }


@pytest.fixture
def stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A store with one healthy widget and one written before the limit existed."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    root = tmp_path / "dashboards"
    root.mkdir()
    (root / "healthy.widget.json").write_text(json.dumps(_widget("healthy")))
    (root / "old.widget.json").write_text(json.dumps(_widget("old", MAX_JSON_NESTING + 88)))
    return root


def test_one_stored_too_deep_file_does_not_hide_the_others(stored: Path) -> None:
    result = CliRunner().invoke(dashboard_app, ["list"], env={"COLUMNS": "200"})
    assert result.exit_code == 1, result.output
    assert "healthy" in result.output
    flat = " ".join(result.output.split())
    assert "old.widget.json" in flat and f"limit is {MAX_JSON_NESTING} levels" in flat


@pytest.mark.parametrize("command", ["show", "export"])
def test_a_stored_too_deep_file_is_not_reported_as_missing(stored: Path, command: str) -> None:
    result = CliRunner().invoke(dashboard_app, [command, "old"])
    flat = " ".join(result.output.split())
    assert result.exit_code == 1
    assert "no widget or dashboard" not in flat and "nested too deeply" in flat


@pytest.mark.parametrize("command", ["show", "export"])
def test_an_id_that_does_not_exist_is_still_reported_as_missing(
    stored: Path, command: str
) -> None:
    result = CliRunner().invoke(dashboard_app, [command, "nobody"])
    assert result.exit_code == 1 and "no widget or dashboard 'nobody'" in result.output


@pytest.mark.parametrize(("depth", "refused"), [(511, False), (512, False), (513, True)])
def test_the_store_does_not_write_a_document_it_cannot_read(
    tmp_path: Path, depth: int, refused: bool
) -> None:
    store = DashboardStore(root=tmp_path)
    widget = load_widget(_widget("w", depth))
    if refused:
        with pytest.raises(WidgetValidationError, match="nested too deeply"):
            store.save_widget(widget)
        assert list(tmp_path.iterdir()) == []
    else:
        store.save_widget(widget)
        assert store.get_widget("w").raw == widget.raw


@pytest.mark.parametrize(("depth", "refused"), [(511, False), (512, False), (513, True)])
def test_the_python_api_applies_the_card_limit(depth: int, refused: bool) -> None:
    card = {"name": "agent", "extra": _nested(depth - 1)}
    if refused:
        with pytest.raises(A2ACardError, match=str(MAX_JSON_NESTING)):
            build_facet(card)
    else:
        assert build_facet(card).card["name"] == "agent"


def test_the_refusal_states_the_room_left_for_an_envelope() -> None:
    with pytest.raises(NestingTooDeepError) as caught:
        loads_bounded(json.dumps(_nested(MAX_JSON_NESTING + 4)), envelope_levels=3)
    assert "512 levels deep (plus 3 for" in str(caught.value)
