"""``nova diff`` sees a model call that started failing.

Model-call pairs compared the request and ``gen_ai.response.choices`` only. A
call with no choices (an embeddings call), or one whose stream failed after the
same partial reply, diffed as unchanged when only the candidate failed, so
``--assert-no-regressions`` passed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from novafabric.diff._engine import DiffEngine


def _capsule(root: Path, name: str, call: dict[str, Any]) -> Path:
    cap = root / name
    cap.mkdir()
    (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
    (cap / "model-calls.jsonl").write_text(json.dumps(call) + "\n")
    return cap


def _call(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "model_call_id": "m1", "parent_span_id": "s1", "status": "success",
        "gen_ai.system": "openai", "gen_ai.request.model": "text-embedding-3-small",
        "gen_ai.request.messages": [], "gen_ai.response.choices": [],
    }
    base.update(over)
    return base


def _error(kind: str) -> dict[str, Any]:
    return {"status": "error", "error": {"type": kind, "message": "boom"}}


def test_success_to_failure_is_a_change(tmp_path: Path) -> None:
    report = DiffEngine().compare(
        _capsule(tmp_path, "a", _call()),
        _capsule(tmp_path, "b", _call(**_error("RateLimitError"))),
    )
    (pair,) = report.model_call_pairs
    assert pair["changed"] and pair["status_changed"]
    assert (pair["status_a"], pair["status_b"]) == ("success", "error")
    assert report.has_changes
    assert report.first_divergence is not None
    assert report.first_divergence["aspects"] == ["status"]


def test_a_different_error_type_is_a_change(tmp_path: Path) -> None:
    report = DiffEngine().compare(
        _capsule(tmp_path, "a", _call(**_error("RateLimitError"))),
        _capsule(tmp_path, "b", _call(**_error("AuthenticationError"))),
    )
    assert report.has_changes


def test_a_record_without_a_status_is_not_a_failure(tmp_path: Path) -> None:
    unstated = _call()
    del unstated["status"]
    report = DiffEngine().compare(
        _capsule(tmp_path, "a", unstated), _capsule(tmp_path, "b", _call())
    )
    assert not report.has_changes
