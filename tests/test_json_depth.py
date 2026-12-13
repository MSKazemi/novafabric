"""One nesting limit for untrusted JSON, the same on every Python version.

The C decoder and encoder give up at very different depths: about 10,000 and 990
on 3.12, over 60,000 on 3.14. Indented output grows with the square of the depth,
so the limit cannot be left to the interpreter.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from novafabric._json_depth import (
    MAX_JSON_NESTING,
    NestingTooDeepError,
    loads_bounded,
)


def _arrays(levels: int) -> str:
    return "[" * levels + "]" * levels


def _objects(levels: int) -> str:
    return '{"a":' * (levels - 1) + "{}" + "}" * (levels - 1)


@pytest.mark.parametrize("build", [_arrays, _objects], ids=["arrays", "objects"])
def test_the_limit_itself_is_accepted(build: Any) -> None:
    text = build(MAX_JSON_NESTING)
    assert loads_bounded(text) == json.loads(text)


@pytest.mark.parametrize("build", [_arrays, _objects], ids=["arrays", "objects"])
def test_one_level_past_the_limit_is_refused(build: Any) -> None:
    with pytest.raises(NestingTooDeepError, match=str(MAX_JSON_NESTING)):
        loads_bounded(build(MAX_JSON_NESTING + 1))


def test_the_refusal_is_caught_by_existing_recursion_handlers() -> None:
    with pytest.raises(RecursionError):
        loads_bounded(_arrays(MAX_JSON_NESTING + 1))


def test_depth_hidden_in_a_later_sibling_is_still_found() -> None:
    text = '{"a": 1, "b": [2, 3], "c": ' + _arrays(MAX_JSON_NESTING) + "}"
    with pytest.raises(NestingTooDeepError):
        loads_bounded(text)


def test_a_wide_shallow_document_is_not_refused() -> None:
    wide = {"items": [[i] for i in range(MAX_JSON_NESTING * 4)]}
    assert loads_bounded(json.dumps(wide)) == wide


def test_brackets_inside_strings_do_not_count() -> None:
    doc = {"text": "[" * (MAX_JSON_NESTING * 4)}
    assert loads_bounded(json.dumps(doc)) == doc


@pytest.mark.parametrize("text", ["1", '"x"', "null", "true"])
def test_scalars_pass_through(text: str) -> None:
    assert loads_bounded(text) == json.loads(text)


def test_malformed_json_still_raises_the_decoder_error() -> None:
    with pytest.raises(json.JSONDecodeError):
        loads_bounded("[1,")


def test_a_document_the_decoder_itself_cannot_read_still_raises() -> None:
    with pytest.raises(RecursionError):
        loads_bounded(_arrays(400_000))


@pytest.mark.parametrize(("levels", "refused"), [(MAX_JSON_NESTING, False), (600, True)])
def test_the_dashboard_file_reader_uses_the_same_limit(
    tmp_path: Any, levels: int, refused: bool
) -> None:
    from novafabric.dashboards._models import WidgetValidationError
    from novafabric.dashboards._store import _read_json

    path = tmp_path / "w.widget.json"
    path.write_text(_arrays(levels))
    if refused:
        with pytest.raises(WidgetValidationError, match="nested too deeply"):
            _read_json(path)
    else:
        assert _read_json(path) == json.loads(_arrays(levels))
