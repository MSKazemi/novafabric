"""The up-front replay checks do not compare every record with every other one.

``replay_support`` runs them on a capsule it did not write, within a time limit.
Each test counts the work done, not the time taken.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.capture import _tool_codec as codec
from novafabric.capture.hooks._python_tool import PAYLOADS_OFF_REASON
from novafabric.replay import _contract, _echo_recovery, _policy
from novafabric.replay._flags import ReplayFlags

N = 300


def _counting(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str
) -> list[int]:
    calls = [0]
    real = getattr(module, name)

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        calls[0] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, wrapped)
    return calls


def test_echo_recovery_reads_each_model_request_once(monkeypatch: pytest.MonkeyPatch) -> None:
    digest = codec.encode_result({"ok": True}, keep_value=False).digest
    tools = [
        {
            "tool_name": "f", "transport": "python", "status": "success", "arguments": {},
            "result": None,
            "extensions": {
                "io.novafabric.tool_surface": "langchain.tool",
                "io.novafabric.langchain_tool_call_id": f"c{i}",
                "io.novafabric.result_digest": digest,
                "io.novafabric.result_codec": "not-servable",
                "io.novafabric.not_servable_reason": PAYLOADS_OFF_REASON,
                "io.novafabric.langchain_tool_seam": "observed",
            },
        }
        for i in range(N)
    ]
    models = [
        {
            "model_call_id": f"m{i}",
            "gen_ai.request.messages": [
                {"role": "tool", "tool_call_id": f"c{i}", "content": '{"ok": true}'}
            ],
        }
        for i in range(N)
    ]
    # A later echo of the same id is not the one read: the first one wins.
    models.append(
        {
            "model_call_id": "late",
            "gen_ai.request.messages": [
                {"role": "tool", "tool_call_id": "c0", "content": "changed"}
            ],
        }
    )
    calls = _counting(monkeypatch, _echo_recovery, "tool_result_messages")
    out = _echo_recovery.recover_tool_results_from_echo(tools, models)
    assert [r["result"] for r in out] == [{"value": {"ok": True}}] * N
    assert out[0]["extensions"][_echo_recovery.SOURCE_MODEL_CALL_EXT] == "m0"
    assert calls[0] <= len(models)


def _mcp(name: str, proxy: bool, started: str, finished: str) -> dict[str, Any]:
    return {
        "transport": "mcp", "tool_name": "f", "arguments": {}, "mcp": {"method": "tools/call"},
        "tool_call_id": name, "started_at": started, "finished_at": finished,
        "extensions": {"io.novafabric.capture_method": "proxy"} if proxy else {},
    }


def test_each_record_s_arguments_are_hashed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    hooks = [_mcp(f"h{i}", False, "1", "4") for i in range(N)]
    # Outside every hook's interval: none of these is a twin, so all are kept.
    outside = [_mcp(f"o{i}", True, "5", "6") for i in range(N)]
    calls = _counting(monkeypatch, _contract, "normalized_arg_hash")
    kept = _contract.interceptable_tool_calls(hooks + outside)
    assert kept == hooks + outside
    assert calls[0] <= 2 * N


def test_a_hook_record_absorbs_one_proxy_twin_in_recorded_order() -> None:
    records = [
        _mcp("h0", False, "1", "4"), _mcp("p0", True, "2", "3"),
        _mcp("h1", False, "1", "4"), _mcp("p1", True, "2", "3"), _mcp("p2", True, "2", "3"),
    ]
    kept = _contract.interceptable_tool_calls(records)
    assert [r["tool_call_id"] for r in kept] == ["h0", "h1", "p2"]


def test_coverage_walks_a_parent_chain_once(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = [
        {
            "tool_call_id": f"t{i}",
            "extensions": {codec.WITHIN_TOOL_CALL_EXT: f"t{i - 1}"} if i else {},
        }
        for i in range(N)
    ]
    coverage = _contract.nested_coverage(chain, lambda record: record["tool_call_id"] == "t3")
    calls = _counting(monkeypatch, _contract, "nested_within")
    covering = [coverage.covering(record) for record in chain]
    assert covering[:4] == [None] * 4
    assert all(found is chain[3] for found in covering[4:])
    assert calls[0] <= 3 * N


def test_coverage_of_a_cycle_or_a_missing_parent_is_none() -> None:
    def rec(name: str, within: str) -> dict[str, Any]:
        return {"tool_call_id": name, "extensions": {codec.WITHIN_TOOL_CALL_EXT: within}}

    records = [rec("a", "b"), rec("b", "a"), rec("c", "a"), rec("d", "gone"), rec("e", "d")]
    coverage = _contract.nested_coverage(records, lambda record: True)
    for _ in range(2):  # the second round answers from what the first remembered
        assert [coverage.covering(r) for r in records[:4]] == [None] * 4
        assert coverage.covering(records[4]) is None


def test_deny_overrides_read_the_calls_once() -> None:
    reads = [0]

    class Record(dict[str, Any]):
        def get(self, key: str, default: Any = None) -> Any:
            reads[0] += key == "tool_name"
            return super().get(key, default)

    policy = {"tool_overrides": [{"tool_name": f"n{i}", "allow": False} for i in range(N)]}
    recorded = [Record(tool_name="n7", transport="shell") for _ in range(N)]
    evaluator = _policy.PolicyEvaluator(policy, ReplayFlags(mode="mocked"))
    assert evaluator.unenforceable_overrides(recorded) == [
        {"tool_name": "n7", "transports": ["shell"]}
    ]
    assert reads[0] <= 3 * N


def test_distinct_not_served_reasons_are_listed_in_first_seen_order() -> None:
    records = [
        {
            "tool_name": "f", "transport": "python", "status": "success",
            "arguments": {}, "result": "ok",
            "extensions": {
                "io.novafabric.tool_surface": "langchain.tool",
                "io.novafabric.langchain_tool_seam": "observed",
                "io.novafabric.result_codec": "not-servable",
                "io.novafabric.not_servable_reason": f"reason {i % 9}",
            },
        }
        for i in range(N)
    ]
    out = _contract.not_served_tool_calls(records)[_contract.TOOL_SURFACE_LANGCHAIN]
    assert out["count"] == N
    assert out["reasons"] == [f"reason {i}" for i in range(_contract.MAX_LISTED_NOT_SERVED_REASONS)]


def test_a_lone_surrogate_in_arguments_is_hashed_not_an_error() -> None:
    records = [_mcp("h0", False, "1", "4"), _mcp("p0", True, "2", "3")]
    for record in records:
        record["arguments"] = {"q": "\ud800"}
    assert [r["tool_call_id"] for r in _contract.interceptable_tool_calls(records)] == ["h0"]
