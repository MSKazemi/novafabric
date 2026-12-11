"""``reject_raw_payloads`` walks iteratively and refuses what it cannot walk (A70).

The walk used to recurse once per container level. A YAML alias such as
``loop: &a [*a]`` in an ``extra="allow"`` field builds a list that contains
itself, so the recursive walk never bottomed out and ended in a
``RecursionError`` traceback. These tests pin the iterative walk: a cycle, or
nesting deeper than ``MAX_PAYLOAD_DEPTH``, raises the named
``BoundaryPayloadError``; shared (non-cyclic) aliases are fine; and the
payload rules and the field paths they report are unchanged.
"""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from novafabric.embodied._boundary import (
    MAX_PAYLOAD_DEPTH,
    BoundaryPayloadError,
    RawPayloadRejectedError,
    reject_raw_payloads,
)


def _nested(levels: int) -> list[Any]:
    """A list whose innermost list sits ``levels`` containers below the root."""
    value: list[Any] = []
    for _ in range(levels):
        value = [value]
    return value


def test_yaml_self_alias_really_contains_itself() -> None:
    """Guard the premise: ``&a [*a]`` loads as a list that is its own element."""
    loaded = yaml.safe_load("loop: &a [*a]\n")
    assert loaded["loop"][0] is loaded["loop"]


def test_a_self_containing_list_raises_the_named_error() -> None:
    loaded = yaml.safe_load("loop: &a [*a]\n")
    with pytest.raises(BoundaryPayloadError) as info:
        reject_raw_payloads(loaded)
    assert info.value.path == "loop[0]"
    assert "contains itself" in str(info.value)


def test_a_self_containing_mapping_raises_the_named_error() -> None:
    loaded = yaml.safe_load("outer: &m {inner: *m}\n")
    assert loaded["outer"]["inner"] is loaded["outer"]
    with pytest.raises(BoundaryPayloadError) as info:
        reject_raw_payloads(loaded)
    assert info.value.path == "outer.inner"


def test_the_error_and_limit_are_public() -> None:
    import novafabric.embodied as embodied

    assert embodied.BoundaryPayloadError is BoundaryPayloadError
    assert embodied.MAX_PAYLOAD_DEPTH == MAX_PAYLOAD_DEPTH == 64
    assert "BoundaryPayloadError" in embodied.__all__
    assert "MAX_PAYLOAD_DEPTH" in embodied.__all__


def test_the_error_is_not_a_value_error() -> None:
    """Pydantic folds a ValueError into ValidationError; the named type must survive."""
    assert not issubclass(BoundaryPayloadError, ValueError)
    assert not issubclass(BoundaryPayloadError, RecursionError)


def test_a_shared_non_cyclic_alias_is_accepted() -> None:
    loaded = yaml.safe_load("a: &x [sha256:1, sha256:2]\nb: *x\nc: *x\n")
    assert loaded["a"] is loaded["b"]
    reject_raw_payloads(loaded)  # no raise: a repeat is not a cycle


def test_nesting_at_the_limit_is_accepted() -> None:
    reject_raw_payloads(_nested(MAX_PAYLOAD_DEPTH))


def test_nesting_past_the_limit_raises_the_named_error() -> None:
    with pytest.raises(BoundaryPayloadError) as info:
        reject_raw_payloads(_nested(MAX_PAYLOAD_DEPTH + 1))
    assert "64 levels" in str(info.value)


def test_very_deep_nesting_raises_the_named_error_not_recursion_error() -> None:
    with pytest.raises(BoundaryPayloadError):
        reject_raw_payloads(_nested(10_000))


def test_payload_named_key_is_still_reported_with_its_path() -> None:
    with pytest.raises(RawPayloadRejectedError) as info:
        reject_raw_payloads({"meta": [{"ok": "sha256:1"}, {"frame_bytes": "x"}]})
    assert info.value.path == "meta[1].frame_bytes"


def test_first_payload_in_depth_first_order_is_the_one_reported() -> None:
    """The iterative walk keeps the recursive walk's order: earlier siblings first."""
    value = {"a": [{"deep": {"raw_dump": "x"}}], "b_payload": "y"}
    with pytest.raises(RawPayloadRejectedError) as info:
        reject_raw_payloads(value)
    assert info.value.path == "a[0].deep.raw_dump"


def test_root_path_prefix_is_kept() -> None:
    with pytest.raises(RawPayloadRejectedError) as info:
        reject_raw_payloads([{"pixels": "x"}], path="extra")
    assert info.value.path == "extra[0].pixels"


def test_error_message_names_the_field_never_the_value() -> None:
    secret = "do-not-print-this-value"
    value: list[Any] = [secret]
    value.append(value)
    with pytest.raises(BoundaryPayloadError) as info:
        reject_raw_payloads({"loop": value})
    assert secret not in str(info.value)
    assert "loop[1]" in str(info.value)
