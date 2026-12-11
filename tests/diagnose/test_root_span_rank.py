"""The run's own root span is the outcome, not a step (ADR-0084, lead decision A27).

Every capture path writes one trace span for the whole run, records its id as the
manifest's ``trace_root_span_id``, gives it no parent, starts it with the run and
marks it ``error`` when the run fails. Covers:
- attribution: root span + a failing tool call -> the tool call ranks first and the
  root span is left out (the note says so); root span alone -> the root span;
- the signal is structural: no ``trace_root_span_id`` in the manifest, or a parent
  on that span, ranks as before;
- causal graph: a call hooked under the root (``parent_span_id`` = root) is a
  causal-root candidate instead of hidden behind it; a deeper failure under a
  failing child stays hidden;
- search_root_cause names lines it could not parse in every note.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from novafabric.diagnose import attribute_failure, causal_root_candidates
from novafabric.diagnose.verify import Verdict, search_root_cause

ROOT = "0000000000000001"


def _root_span(*, status: str = "error", parent: str | None = None) -> dict:
    return {
        "span_id": ROOT,
        "parent_span_id": parent,
        "name": "novafabric.capture",
        "started_at": "2026-06-11T10:00:00.000000Z",
        "status": status,
        # A non-zero exit code is itself an error signal, so an "ok" root exits 0.
        "attributes": {
            "command": ["python", "agent.py"],
            "exit_code": 1 if status == "error" else 0,
        },
    }


def _tool(span_id: str, *, status: str, parent: str | None = ROOT,
          started_at: str = "2026-06-11T10:00:01.000000Z") -> dict:
    rec: dict = {
        "span_id": span_id,
        "parent_span_id": parent,
        "tool_name": "http_post",
        "status": status,
        "started_at": started_at,
    }
    if status == "error":
        rec["error"] = "request failed: rejected"
    return rec


def _capsule(
    root: Path,
    run_id: str,
    *,
    trace: list[dict],
    tool_calls: list[dict] | None = None,
    root_span_id: str | None = ROOT,
    extra_trace_lines: list[str] | None = None,
) -> Path:
    cap = root / run_id
    cap.mkdir(parents=True)
    manifest: dict = {
        "run_id": run_id,
        "status": "failure",
        "trace_ref": "trace.jsonl",
        "tool_calls_ref": "tool-calls.jsonl",
        "model_calls_ref": "model-calls.jsonl",
    }
    if root_span_id is not None:
        manifest["trace_root_span_id"] = root_span_id
    (cap / "capsule.yaml").write_text(yaml.dump(manifest))
    lines = [json.dumps(r) for r in trace] + list(extra_trace_lines or [])
    (cap / "trace.jsonl").write_text("".join(line + "\n" for line in lines))
    (cap / "tool-calls.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in (tool_calls or []))
    )
    (cap / "model-calls.jsonl").write_text("")
    return cap


class TestAttributionLeavesOutTheRunRoot:
    def test_failing_tool_call_outranks_the_root_span(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path, "run-a", trace=[_root_span()], tool_calls=[_tool("t1", status="error")]
        )
        result = attribute_failure(cap)

        assert result.responsible is not None
        assert result.responsible.step_id == "t1"
        assert ROOT not in [s.step_id for s in result.ranked]
        assert f"root span '{ROOT}'" in result.note
        assert result.note.startswith("Scores are relative ranking weights")

    def test_root_span_is_the_answer_when_it_is_the_only_error(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path, "run-b", trace=[_root_span()], tool_calls=[_tool("t1", status="ok")]
        )
        result = attribute_failure(cap)

        assert result.responsible is not None
        assert result.responsible.step_id == ROOT
        assert "root span" not in result.note

    def test_no_root_id_in_the_manifest_ranks_as_before(self, tmp_path: Path) -> None:
        # Structure, not the name "novafabric.capture", is the signal.
        cap = _capsule(
            tmp_path,
            "run-c",
            trace=[_root_span()],
            tool_calls=[_tool("t1", status="error")],
            root_span_id=None,
        )
        result = attribute_failure(cap)

        assert result.responsible is not None
        assert result.responsible.step_id == ROOT  # earliest-error bias, unchanged
        assert {s.step_id for s in result.ranked} == {ROOT, "t1"}

    def test_a_root_id_span_with_a_parent_is_not_the_run_root(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path,
            "run-d",
            trace=[_root_span(parent="ffffffffffffffff")],
            tool_calls=[_tool("t1", status="error")],
        )
        result = attribute_failure(cap)

        assert ROOT in [s.step_id for s in result.ranked]


class TestCausalGraphNoLongerHidesCallsBehindTheRoot:
    def test_child_with_parent_span_id_is_a_candidate(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path, "run-e", trace=[_root_span()], tool_calls=[_tool("t1", status="error")]
        )
        attr = causal_root_candidates(cap)

        ids = [c.step_id for c in attr.root_candidates]
        assert ids == ["t1"]
        assert attr.root_candidates[0].depth == 1
        assert attr.n_error_nodes == 2  # the root still counts as an error node
        assert f"root span '{ROOT}'" in attr.note

    def test_root_alone_is_the_candidate(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path, "run-f", trace=[_root_span()])
        attr = causal_root_candidates(cap)

        assert [c.step_id for c in attr.root_candidates] == [ROOT]

    def test_failure_under_a_failing_child_stays_hidden(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path,
            "run-g",
            trace=[_root_span()],
            tool_calls=[
                _tool("t1", status="error"),
                _tool("t2", status="error", parent="t1",
                      started_at="2026-06-11T10:00:02.000000Z"),
            ],
        )
        attr = causal_root_candidates(cap)

        assert [c.step_id for c in attr.root_candidates] == ["t1"]


class TestSearchNamesUnreadableLines:
    def test_no_candidate_note_names_the_cut_off_line(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path,
            "run-h",
            trace=[_root_span(status="ok")],
            extra_trace_lines=['{"span_id": "s9", "status": "error", "error": "x"'],
            root_span_id=None,
        )
        search = search_root_cause(cap, replays_base_dir=tmp_path / "replays")

        assert search.confirmed is None
        assert "nothing to search" in search.note
        assert "in the lines that could be parsed" in search.note
        assert "1 malformed line(s) (1 in trace.jsonl)" in search.note
        assert search.skipped_malformed_lines == {"trace.jsonl": 1}
        assert search.as_dict()["skipped_malformed_lines"] == {"trace.jsonl": 1}

    def test_searched_candidates_note_names_the_cut_off_line(self, tmp_path: Path) -> None:
        # A tool candidate is not auto-intervenable: INCONCLUSIVE, no replay run.
        cap = _capsule(
            tmp_path,
            "run-i",
            trace=[_root_span()],
            tool_calls=[_tool("t1", status="error")],
            extra_trace_lines=["not json"],
        )
        search = search_root_cause(cap, replays_base_dir=tmp_path / "replays")

        assert [a.step_id for a in search.attempts] == ["t1"]
        assert search.attempts[0].verdict is Verdict.INCONCLUSIVE
        assert "malformed line(s)" in search.note
        assert "not in this ranking" in search.note

    def test_clean_capsule_reports_no_skipped_lines(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path, "run-j", trace=[_root_span(status="ok")], root_span_id=None)
        search = search_root_cause(cap, replays_base_dir=tmp_path / "replays")

        assert search.skipped_malformed_lines == {}
        assert "malformed" not in search.note
        assert search.note == "no failing causal-root candidate found; nothing to search"
