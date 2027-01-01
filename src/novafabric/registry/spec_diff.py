"""Field-level comparison of two asset specs (or prompt bodies).

One implementation for ``nova asset diff``, ``nova diff name@v``,
``nova prompt diff`` and ``GET /api/assets/{name}/diff``, so they cannot
disagree about what counts as a change.
"""

from __future__ import annotations

from typing import Any

from novafabric.diff._engine import values_differ

_Path = tuple[str | int, ...]


def _flatten(value: Any, path: _Path, out: dict[_Path, Any], expand_lists: bool) -> None:
    """Record the leaves under *value*. An empty object or list is a leaf itself:
    flattening it to nothing made adding or removing it invisible."""
    if isinstance(value, dict) and value:
        for key, item in value.items():
            _flatten(item, (*path, key), out, expand_lists)
    elif expand_lists and isinstance(value, list) and value:
        for index, item in enumerate(value):
            if isinstance(item, dict):
                _flatten(item, (*path, index), out, expand_lists)
            else:
                out[(*path, index)] = item
    else:
        out[path] = value


def _dotted(path: _Path) -> str:
    text = ""
    for part in path:
        if isinstance(part, int):
            text += f"[{part}]"
        else:
            text = f"{text}.{part}" if text else part
    return text


def _one_sided(here: dict[_Path, Any], other: dict[_Path, Any]) -> dict[str, Any]:
    """Leaves only *here*. An empty container that the other side merely filled
    is left out: the members are reported, and the container itself still exists."""
    result: dict[str, Any] = {}
    parents: set[_Path] | None = None
    for path in sorted(here.keys() - other.keys(), key=_dotted):
        value = here[path]
        if isinstance(value, (dict, list)) and not value:
            # Once for all: a spec can have as many empty containers as leaves.
            if parents is None:
                parents = {p[:end] for p in other for end in range(1, len(p))}
            if path in parents:
                continue
        result[_dotted(path)] = value
    return result


def spec_field_diff(
    spec_a: dict[str, Any], spec_b: dict[str, Any], *, expand_lists: bool = False
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """``(added, removed, changed)`` keyed by dotted path, in key order.

    ``changed`` values are ``{"from": ..., "to": ...}``. A boolean is never equal
    to a number (:func:`~novafabric.diff._engine.values_differ`).
    """
    flat_a: dict[_Path, Any] = {}
    flat_b: dict[_Path, Any] = {}
    for key, value in spec_a.items():
        _flatten(value, (key,), flat_a, expand_lists)
    for key, value in spec_b.items():
        _flatten(value, (key,), flat_b, expand_lists)
    changed = {
        _dotted(path): {"from": flat_a[path], "to": flat_b[path]}
        for path in sorted(flat_a.keys() & flat_b.keys(), key=_dotted)
        if values_differ(flat_a[path], flat_b[path])
    }
    return _one_sided(flat_b, flat_a), _one_sided(flat_a, flat_b), changed
