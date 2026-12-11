"""`nova diagnose` on a damaged capsule: never a confident answer from evidence it could not read.

Covers:
- a malformed stream line (cut-off write, not an object, an integer too long to
  convert, nesting too deep) is counted in ``skipped_malformed_lines`` and named in
  the note, instead of silently dropped;
- when the only failing record is unreadable, the note no longer says "No error
  signal found in capsule";
- a non-string ``started_at`` / ``run_id`` no longer crashes the ranking;
- a ``capsule.yaml`` that is not a YAML mapping raises ``CapsuleRequiredFileError``
  (CLI: one ``error:`` line, exit 2) for attribution, causal graph and claim audit,
  without quoting the manifest text;
- a clean capsule and an empty manifest behave as before.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.diagnose import (
    AgentErrorTaxonomy,
    attribute_failure,
    audit_claims,
    causal_root_candidates,
)

_RANKING = "Scores are relative ranking weights"


def _capsule(root: Path, run_id: str, trace_lines: list[str], *, manifest: str | None = None) -> Path:
    cap = root / run_id
    cap.mkdir(parents=True)
    if manifest is None:
        manifest = yaml.dump(
            {"run_id": run_id, "status": "failure", "trace_ref": "trace.jsonl"}
        )
    (cap / "capsule.yaml").write_text(manifest)
    (cap / "trace.jsonl").write_text("".join(line + "\n" for line in trace_lines))
    return cap


def _span(span_id: str, *, status: str, started_at: object = "2026-06-11T10:00:00.000Z",
          **extra: object) -> str:
    rec: dict[str, object] = {
        "span_id": span_id,
        "name": f"step.{span_id}",
        "started_at": started_at,
        "status": status,
    }
    rec.update(extra)
    return json.dumps(rec)


class TestMalformedStreamLines:
    def test_malformed_line_is_counted_and_named_in_the_note(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path,
            "run-cut",
            [
                _span("s1", status="ok"),
                '{"span_id": "s2", "status": "err',  # write cut off by the crash
                _span("s3", status="error", error="tool call rejected",
                      started_at="2026-06-11T10:00:02.000Z"),
            ],
        )
        result = attribute_failure(cap)

        assert result.responsible is not None
        assert result.responsible.step_id == "s3"
        assert result.skipped_malformed_lines == {"trace.jsonl": 1}
        assert "1 malformed line(s) (1 in trace.jsonl)" in result.note
        assert "not in this ranking" in result.note
        assert _RANKING in result.note
        assert result.as_dict()["skipped_malformed_lines"] == {"trace.jsonl": 1}

    def test_unreadable_only_failure_is_not_reported_as_no_error_in_capsule(
        self, tmp_path: Path
    ) -> None:
        # The one failing record is the unreadable line: the old note said
        # "No error signal found in capsule", a confident claim it never checked.
        cap = _capsule(
            tmp_path,
            "run-hidden",
            [_span("s1", status="ok"), '{"span_id": "s2", "status": "error", "error": "x"'],
        )
        result = attribute_failure(cap)

        assert result.responsible is None
        assert result.taxonomy == AgentErrorTaxonomy.UNKNOWN
        assert "No error signal found in capsule" not in result.note
        assert "in the lines that could be parsed" in result.note
        assert "not in this ranking" in result.note
        assert result.skipped_malformed_lines == {"trace.jsonl": 1}

    def test_every_kind_of_unparseable_line_is_counted(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path,
            "run-odd",
            [
                "[1, 2]",  # JSON, not an object
                '"just a string"',  # JSON, not an object
                '{"n": ' + "9" * 5000 + "}",  # int over the str-digits limit: ValueError
                "[" * 100_000 + "]" * 100_000,  # nesting too deep: RecursionError
                "not json at all",
                "",  # blank lines are not records and are not counted
                _span("s1", status="error", error="tool call rejected"),
            ],
        )
        result = attribute_failure(cap)

        assert result.skipped_malformed_lines == {"trace.jsonl": 5}
        assert result.responsible is not None
        assert result.responsible.step_id == "s1"

    def test_clean_capsule_reports_no_skipped_lines(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path,
            "run-clean",
            [_span("s1", status="error", error="tool call rejected")],
        )
        result = attribute_failure(cap)

        assert result.skipped_malformed_lines == {}
        assert result.as_dict()["skipped_malformed_lines"] == {}
        assert "malformed" not in result.note
        assert result.note.startswith(_RANKING)

    def test_clean_capsule_with_no_error_keeps_the_original_note(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path, "run-ok", [_span("s1", status="ok")])
        result = attribute_failure(cap)

        assert result.responsible is None
        assert result.note.startswith("No error signal found in capsule; cannot attribute")


class TestNonStringFields:
    def test_numeric_started_at_does_not_crash_the_ranking(self, tmp_path: Path) -> None:
        # Sorting a number against an ISO string raised TypeError.
        cap = _capsule(
            tmp_path,
            "run-epoch",
            [
                _span("s1", status="error", error="tool failed", started_at=1718100000),
                _span("s2", status="error", error="tool failed",
                      started_at="2026-06-11T10:00:05.000Z"),
            ],
        )
        result = attribute_failure(cap)

        assert result.responsible is not None
        assert {s.step_id for s in result.ranked} == {"s1", "s2"}

    def test_list_run_id_does_not_crash_the_downstream_lookup(self, tmp_path: Path) -> None:
        # `["w"] in set()` raised TypeError: unhashable type.
        cap = _capsule(
            tmp_path,
            "run-listid",
            [_span("s1", status="error", error="tool failed", run_id=["w"])],
        )
        result = attribute_failure(cap)

        assert result.responsible is not None
        assert result.responsible.step_id == "s1"


_READERS: dict[str, Callable[[Path], object]] = {
    "attribution": attribute_failure,
    "causal-graph": causal_root_candidates,
    "claim-audit": audit_claims,
}

_BAD_MANIFESTS: dict[str, tuple[str, str]] = {
    "syntax-error": ("password: hunter2\n- item\n", "not valid YAML"),
    "list": ("- hunter2\n- b\n", "not a YAML mapping but a list"),
    "scalar": ("hunter2\n", "not a YAML mapping but a str"),
    "huge-int": ("run_id: " + "9" * 5000 + "\nstatus: hunter2\n", "not valid YAML"),
}


class TestUnusableManifest:
    @pytest.mark.parametrize("reader", sorted(_READERS))
    @pytest.mark.parametrize("shape", sorted(_BAD_MANIFESTS))
    def test_manifest_that_is_not_a_mapping_is_refused_by_name(
        self, tmp_path: Path, reader: str, shape: str
    ) -> None:
        text, reason = _BAD_MANIFESTS[shape]
        cap = _capsule(tmp_path, "run-bad", [_span("s1", status="ok")], manifest=text)

        with pytest.raises(CapsuleRequiredFileError) as info:
            _READERS[reader](cap)

        assert info.value.rel == "capsule.yaml"
        assert reason in info.value.reason
        # The parser's message quotes manifest text; it is never repeated.
        assert "hunter2" not in str(info.value)

    def test_syntax_error_names_the_line(self, tmp_path: Path) -> None:
        cap = _capsule(
            tmp_path, "run-line", [], manifest="run_id: r\nstatus: failure\n- item\n"
        )
        with pytest.raises(CapsuleRequiredFileError) as info:
            attribute_failure(cap)
        assert "at line 3" in info.value.reason

    @pytest.mark.parametrize("reader", sorted(_READERS))
    def test_empty_manifest_is_still_an_empty_mapping(self, tmp_path: Path, reader: str) -> None:
        cap = _capsule(tmp_path, "run-empty", [_span("s1", status="ok")], manifest="")
        _READERS[reader](cap)  # no raise: an empty file is an empty manifest, as before

    def test_cli_prints_one_error_line_and_exits_2(self, tmp_path: Path) -> None:
        from novafabric.cli.main import app

        _capsule(tmp_path, "run-cli", [], manifest="password: hunter2\n- item\n")
        result = CliRunner().invoke(app, ["diagnose", "run-cli", "--capsule-dir", str(tmp_path)])

        assert isinstance(result.exception, SystemExit), repr(result.exception)
        assert result.exit_code == 2, result.output
        assert "error:" in result.output
        assert "capsule.yaml" in result.output
        assert "hunter2" not in result.output
