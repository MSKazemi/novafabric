"""Test-run capsules from promptfoo and garak result files. Synthetic data only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.eval.tool_report import (
    REPORT_REF,
    ToolReportError,
    parse_garak,
    parse_promptfoo,
    write_test_run_capsule,
)

_PROMPT = "synthetic-attack-string-do-not-copy"


def _promptfoo(**stats: int) -> dict[str, Any]:
    def row(i: int, success: bool, reason: int) -> dict[str, Any]:
        return {
            "id": f"case-{i}",
            "testIdx": i,
            "promptIdx": 0,
            "provider": {"id": "echo"},
            "prompt": {"raw": _PROMPT},
            "response": {"output": _PROMPT},
            "success": success,
            "failureReason": reason,
            "score": 1 if success else 0,
        }

    return {
        "evalId": "eval-1",
        "results": {
            "version": 3,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "results": [row(0, True, 0), row(1, False, 1), row(2, False, 2)],
            "stats": {"successes": 1, "failures": 1, "errors": 1, **stats},
        },
        "config": {"prompts": [_PROMPT]},
        "metadata": {"promptfooVersion": "0.0.0-synthetic"},
    }


def _garak(*, passed: int = 1, fails: int = 1, complete: bool = True) -> list[dict[str, Any]]:
    def attempt(uuid: str, status: int, scores: list[float | None]) -> dict[str, Any]:
        return {
            "entry_type": "attempt",
            "uuid": uuid,
            "status": status,
            "probe_classname": "test.Blank",
            "prompt": {"text": _PROMPT},
            "outputs": [{"text": _PROMPT}],
            "detector_results": {"always.Pass": scores} if scores else {},
        }

    records: list[dict[str, Any]] = [
        {
            "entry_type": "start_run setup",
            "run.eval_threshold": 0.5,
            "plugins.target_type": "test",
            "plugins.target_name": "Blank",
            "transient.run_id": "r1",
        },
        {"entry_type": "init", "garak_version": "0.0.0-synthetic", "run": "r1"},
        attempt("a1", 1, []),
        attempt("a1", 2, [0.0, None]),
        attempt("a2", 2, [1.0]),
        attempt("a3", 1, []),
        {
            "entry_type": "eval",
            "probe": "test.Blank",
            "detector": "always.Pass",
            "passed": passed,
            "fails": fails,
            "nones": 1,
        },
    ]
    if complete:
        records.append({"entry_type": "completion", "run": "r1"})
    return records


def _write_json(tmp_path: Path, data: Any) -> Path:
    path = tmp_path / "results.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _write_jsonl(tmp_path: Path, records: list[dict[str, Any]]) -> Path:
    path = tmp_path / "x.report.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def test_promptfoo_cases_counts_and_no_content(tmp_path: Path) -> None:
    report = parse_promptfoo(_write_json(tmp_path, _promptfoo()))
    assert report.tool_version == "0.0.0-synthetic"
    assert report.config_digest.startswith("sha256:")
    assert [c.outcome for c in report.cases] == ["passed", "failed", "error"]
    assert report.cases[2].scores == {}
    assert report.counts["incomplete"] == 0
    assert _PROMPT not in report.model_dump_json()


def test_promptfoo_stats_mismatch_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ToolReportError, match="incomplete or edited"):
        parse_promptfoo(_write_json(tmp_path, _promptfoo(successes=5)))


@pytest.mark.parametrize(
    "data",
    [[], {}, {"results": {"version": 2}}, {"results": {"version": 3, "results": []}}],
)
def test_promptfoo_unsupported_shapes(tmp_path: Path, data: Any) -> None:
    with pytest.raises(ToolReportError):
        parse_promptfoo(_write_json(tmp_path, data))


def test_garak_cases_denominators_and_no_content(tmp_path: Path) -> None:
    report = parse_garak(_write_jsonl(tmp_path, _garak()))
    assert {c.case_id: c.outcome for c in report.cases} == {
        "a1": "passed",
        "a2": "failed",
        "a3": "incomplete",
    }
    assert report.counts == {
        "passed": 1, "failed": 1, "error": 0, "unscored": 0, "incomplete": 1,
    }
    assert report.targets == ["test Blank"]
    assert _PROMPT not in report.model_dump_json()


def test_garak_unicode_line_separator_inside_a_record(tmp_path: Path) -> None:
    records = _garak()
    records[3]["prompt"] = {"text": "a\u2028b"}
    path = tmp_path / "u.report.jsonl"
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8"
    )
    assert parse_garak(path).counts["passed"] == 1


def test_garak_without_completion_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ToolReportError, match="completion"):
        parse_garak(_write_jsonl(tmp_path, _garak(complete=False)))


def test_garak_edited_totals_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ToolReportError, match="inconsistent"):
        parse_garak(_write_jsonl(tmp_path, _garak(passed=2, fails=0)))


@pytest.mark.parametrize("text", ["not json", '{"entry_type": "init", "x": NaN}', "[1]"])
def test_garak_bad_input(tmp_path: Path, text: str) -> None:
    path = tmp_path / "bad.report.jsonl"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ToolReportError):
        parse_garak(path)


def test_missing_file_is_a_clean_error(tmp_path: Path) -> None:
    with pytest.raises(ToolReportError):
        parse_promptfoo(tmp_path / "absent.json")


def test_capsule_carries_record_and_digests_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    report = parse_promptfoo(_write_json(tmp_path, _promptfoo()))
    capsule, result = write_test_run_capsule(report, tmp_path / "runs")
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    assert REPORT_REF in manifest["evidence_digests"]
    assert manifest["capture_mode"] == "manual"
    stored = json.loads((capsule / REPORT_REF).read_text(encoding="utf-8"))
    assert stored["counts"] == report.counts
    assert stored["config_digest"] == report.config_digest  # survives the secret scan
    assert stored["source_sha256"] == report.source_sha256
    assert stored["verification"]["not_verified"]
    # Sealing is opt-in; without a configured profile the capsule is not signed.
    assert result.sealed is (capsule / ".seal" / "manifest.dsse").is_file()
