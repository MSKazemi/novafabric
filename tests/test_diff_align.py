from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

import pytest

from novafabric.diff import _align
from novafabric.diff._align import align_model_calls, align_tool_calls


def _mc(span_id: str, call_id: str = "") -> dict:
    return {"model_call_id": call_id or span_id, "parent_span_id": span_id}


def _tc(tool_name: str, call_id: str, arguments: dict | None = None) -> dict:
    return {"tool_call_id": call_id, "tool_name": tool_name, "arguments": arguments or {}}


class TestAlignModelCalls:
    def test_identical_lists(self) -> None:
        calls = [_mc("span1"), _mc("span2")]
        pairs = align_model_calls(calls, calls)
        assert len(pairs) == 2
        for a, b in pairs:
            assert a is not None and b is not None

    def test_empty_both(self) -> None:
        assert align_model_calls([], []) == []

    def test_added_call_in_b(self) -> None:
        a = [_mc("span1")]
        b = [_mc("span1"), _mc("span2")]
        pairs = align_model_calls(a, b)
        # span1 matched, span2 unmatched (added)
        matched = [(x, y) for x, y in pairs if x is not None and y is not None]
        added = [(x, y) for x, y in pairs if x is None]
        assert len(matched) == 1
        assert len(added) == 1

    def test_removed_call_in_b(self) -> None:
        a = [_mc("span1"), _mc("span2")]
        b = [_mc("span1")]
        pairs = align_model_calls(a, b)
        removed = [(x, y) for x, y in pairs if y is None]
        assert len(removed) == 1
        assert removed[0][0]["parent_span_id"] == "span2"

    def test_different_spans_fall_back_to_sequence_position(self) -> None:
        # Spec (diff-report-v1 §alignment, docstring): span match first, THEN
        # sequence position. This test used to pin "never pair", which made two
        # separate captures (fresh root span each) impossible to compare.
        a = [_mc("spanA")]
        b = [_mc("spanB")]
        pairs = align_model_calls(a, b)
        assert len(pairs) == 1
        x, y = pairs[0]
        assert x is not None and y is not None


class TestAlignToolCalls:
    def test_matched_by_name_and_args(self) -> None:
        a = [_tc("search", "ID1", {"q": "hello"})]
        b = [_tc("search", "ID2", {"q": "hello"})]  # different ID, same args
        pairs = align_tool_calls(a, b)
        assert len(pairs) == 1
        x, y = pairs[0]
        assert x is not None and y is not None
        assert x["tool_call_id"] == "ID1"
        assert y["tool_call_id"] == "ID2"

    def test_added_tool(self) -> None:
        a = [_tc("fetch", "A", {"url": "http://x"})]
        b = [_tc("fetch", "A", {"url": "http://x"}), _tc("post", "B", {})]
        pairs = align_tool_calls(a, b)
        added = [p for p in pairs if p[0] is None]
        assert len(added) == 1
        assert added[0][1]["tool_name"] == "post"

    def test_empty_both(self) -> None:
        assert align_tool_calls([], []) == []

    def test_arg_hash_order_independent(self) -> None:
        a = [_tc("call", "A", {"b": 2, "a": 1})]
        b = [_tc("call", "B", {"a": 1, "b": 2})]
        pairs = align_tool_calls(a, b)
        assert len(pairs) == 1
        x, y = pairs[0]
        assert x is not None and y is not None


class TestEqualKeySequences:
    """Two runs that made the same calls in the same order (issue #270).

    ``SequenceMatcher`` on two equal sequences of a few repeated keys (tool names)
    costs the square of the call count; its answer is one "equal" block, so it
    does not need to run.
    """

    @pytest.fixture
    def no_matcher(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def refuse(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("SequenceMatcher ran on two equal key sequences")

        monkeypatch.setattr(_align, "SequenceMatcher", refuse)

    def test_tool_calls_with_new_arguments_pair_by_position(self, no_matcher: None) -> None:
        names = ["search", "read_file", "run_tests"]
        a = [_tc(names[i % 3], f"a{i}", {"path": f"/tmp/a/{i}"}) for i in range(9)]
        b = [_tc(names[i % 3], f"b{i}", {"path": f"/tmp/b/{i}"}) for i in range(9)]
        assert align_tool_calls(a, b) == list(zip(a, b, strict=True))

    def test_model_calls_of_equal_requests_pair_by_position(self, no_matcher: None) -> None:
        a = [_mc("root", f"a{i}") for i in range(5)]
        b = [_mc("root", f"b{i}") for i in range(5)]
        assert align_model_calls(a, b) == list(zip(a, b, strict=True))

    def test_nothing_on_either_side_is_no_pair(self, no_matcher: None) -> None:
        assert align_tool_calls([], []) == []

    @pytest.mark.parametrize("keys", [["a"], ["a", "a", "a"], ["a", "b", "a", "b", "c", "a"]])
    def test_the_answer_is_the_matchers_own(self, keys: list[str]) -> None:
        opcodes = SequenceMatcher(None, keys, list(keys), autojunk=False).get_opcodes()
        assert opcodes == [("equal", 0, len(keys), 0, len(keys))]

    def test_one_call_more_still_uses_the_matcher(self) -> None:
        a = [_tc("search", "a0", {"n": 1}), _tc("read_file", "a1", {"n": 2})]
        b = [_tc("search", "b0", {"n": 3}), _tc("write", "b1"), _tc("read_file", "b2", {"n": 4})]
        pairs = align_tool_calls(a, b)
        assert pairs == [(a[0], b[0]), (a[1], b[2]), (None, b[1])]

