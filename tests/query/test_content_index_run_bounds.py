"""The content index reads capsules in the background, so one run is bounded.

A run over a limit is indexed in part: what fits is searchable, the dropped
records are counted in ``capsule_index_state.skipped`` and a warning names the
run. Nothing is dropped silently and nothing raises.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

import pytest
import yaml

from novafabric.query import content_index as ci

requires_fts5 = pytest.mark.skipif(not ci.fts5_available(), reason="sqlite build lacks FTS5")

LINE_KB = "NOVA_CONTENT_INDEX_MAX_LINE_KB"
RUN_KB = "NOVA_CONTENT_INDEX_MAX_RUN_KB"
LINE_VALUES = "NOVA_CONTENT_INDEX_MAX_LINE_VALUES"


def _model_line(text: str) -> str:
    return json.dumps({"gen_ai.request.messages": [{"content": text}]}) + "\n"


def _capsule(tmp_path: Path, *lines: str, command: str = "agent.py") -> Path:
    cap = tmp_path / "r1"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.dump({"run_id": "r1", "command": [command]}))
    (cap / "model-calls.jsonl").write_text("".join(lines), encoding="utf-8")
    return cap


def _texts(docs: list[ci.Doc]) -> str:
    return " ".join(d.text for d in docs)


class TestRunLimit:
    def test_run_over_the_limit_is_indexed_in_part_and_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv(RUN_KB, "2")
        cap = _capsule(
            tmp_path,
            *[_model_line(f"marker{i} " + "x" * 800) for i in range(6)],
        )
        (cap / "trace.jsonl").write_text(json.dumps({"name": "latestep"}) + "\n")

        with caplog.at_level(logging.WARNING, logger=ci.__name__):
            docs, skipped = ci.extract_docs(cap, "r1")

        assert [d.line_no for d in docs if d.ref == "model-calls.jsonl"] == [1, 2]
        assert skipped == 5  # four model calls and the trace record
        assert "latestep" not in _texts(docs)
        warnings = [r.getMessage() for r in caplog.records]
        assert len(warnings) == 1
        assert "r1" in warnings[0] and "partially indexed" in warnings[0]
        assert RUN_KB in warnings[0]

    def test_manifest_stays_searchable_over_the_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(RUN_KB, "1")
        cap = _capsule(tmp_path, _model_line("x" * 5000), command="findme.py")

        docs, skipped = ci.extract_docs(cap, "r1")

        assert [d.stream for d in docs] == ["capsule-yaml"]
        assert "findme.py" in docs[0].text
        assert skipped == 1

    def test_limit_counts_encoded_bytes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(RUN_KB, "1")
        cap = _capsule(tmp_path, _model_line("é" * 400), _model_line("é" * 400))

        docs, skipped = ci.extract_docs(cap, "r1")

        assert [d.line_no for d in docs if d.ref == "model-calls.jsonl"] == [1]
        assert skipped == 1

    def test_run_inside_the_limit_is_whole_and_quiet(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        cap = _capsule(tmp_path, _model_line("alpha"), _model_line("beta"))

        with caplog.at_level(logging.WARNING, logger=ci.__name__):
            docs, skipped = ci.extract_docs(cap, "r1")

        assert skipped == 0 and len(docs) == 3
        assert not caplog.records

    @pytest.mark.parametrize("raw", ["", "lots", "1.5"])
    def test_unusable_setting_gets_the_default(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        monkeypatch.setenv(RUN_KB, raw)
        monkeypatch.setenv(LINE_KB, raw)
        monkeypatch.setenv(LINE_VALUES, raw)
        assert ci._max_run_bytes() == ci.DEFAULT_MAX_RUN_BYTES
        assert ci._max_line_bytes() == ci.DEFAULT_MAX_LINE_BYTES
        assert ci._max_line_values() == ci.DEFAULT_MAX_LINE_VALUES


class TestLineLimits:
    def test_oversize_line_is_skipped_and_later_lines_are_indexed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv(LINE_KB, "1")
        cap = _capsule(
            tmp_path,
            _model_line("before"),
            _model_line("toolong " * 1000),
            _model_line("after"),
        )

        with caplog.at_level(logging.WARNING, logger=ci.__name__):
            docs, skipped = ci.extract_docs(cap, "r1")

        assert [d.line_no for d in docs if d.ref == "model-calls.jsonl"] == [1, 3]
        assert skipped == 1
        assert "toolong" not in _texts(docs)
        assert any(LINE_KB in r.getMessage() for r in caplog.records)

    def test_oversize_last_line_without_newline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(LINE_KB, "1")
        cap = _capsule(tmp_path, _model_line("before"), _model_line("y" * 3000).rstrip("\n"))

        docs, skipped = ci.extract_docs(cap, "r1")

        assert [d.line_no for d in docs if d.ref == "model-calls.jsonl"] == [1]
        assert skipped == 1

    def test_line_of_exactly_the_limit_is_indexed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(LINE_KB, "1")
        pad = 1024 - len(_model_line("").rstrip("\n"))
        cap = _capsule(tmp_path, _model_line("z" * pad), _model_line("next"))

        docs, skipped = ci.extract_docs(cap, "r1")

        assert [d.line_no for d in docs if d.ref == "model-calls.jsonl"] == [1, 2]
        assert skipped == 0

    def test_line_with_too_many_values_is_not_parsed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv(LINE_VALUES, "50")
        dense = json.dumps({"gen_ai.request.messages": [{"content": "dense"}], "p": [{}] * 100})
        cap = _capsule(tmp_path, dense + "\n", _model_line("after"))

        with caplog.at_level(logging.WARNING, logger=ci.__name__):
            docs, skipped = ci.extract_docs(cap, "r1")

        assert [d.line_no for d in docs if d.ref == "model-calls.jsonl"] == [2]
        assert skipped == 1
        assert any("partially indexed" in r.getMessage() for r in caplog.records)

    def test_unicode_line_separator_inside_a_string_does_not_split_the_record(
        self, tmp_path: Path
    ) -> None:
        record = json.dumps(
            {"gen_ai.request.messages": [{"content": "first\u2028second"}]}, ensure_ascii=False
        )
        cap = _capsule(tmp_path, record + "\r\n", _model_line("after"))

        docs, skipped = ci.extract_docs(cap, "r1")

        assert [d.line_no for d in docs if d.ref == "model-calls.jsonl"] == [1, 2]
        assert skipped == 0


@requires_fts5
class TestRecordedStatus:
    def test_partial_run_is_searchable_and_recorded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.registry.runs_cache import ensure_runs_cache

        monkeypatch.setenv(RUN_KB, "1")
        cap = _capsule(tmp_path, _model_line("keptword"), _model_line("x" * 5000))
        conn = sqlite3.connect(tmp_path / "registry.db")
        try:
            ensure_runs_cache(conn)
            ci.maybe_index_capsule(conn, cap, "r1")

            assert [h.run_id for h in ci.search_content(conn, "keptword")] == ["r1"]
            row = conn.execute(
                "SELECT doc_count, skipped FROM capsule_index_state WHERE run_id='r1'"
            ).fetchone()
            assert row == (2, 1)
        finally:
            conn.close()
