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
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.query import content_index as ci

requires_fts5 = pytest.mark.skipif(not ci.fts5_available(), reason="sqlite build lacks FTS5")

LINE_KB = "NOVA_CONTENT_INDEX_MAX_LINE_KB"
RUN_KB = "NOVA_CONTENT_INDEX_MAX_RUN_KB"
LINE_VALUES = "NOVA_CONTENT_INDEX_MAX_LINE_VALUES"
MANIFEST_KB = "NOVA_CONTENT_INDEX_MAX_MANIFEST_KB"
DOCS = "NOVA_CONTENT_INDEX_MAX_DOCS"
runner = CliRunner()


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
        assert skipped == 4  # the model calls that did not fit
        assert "latestep" in _texts(docs)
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


def _lines(path: Path, records: list[dict[str, object]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _refs(docs: list[ci.Doc]) -> list[str]:
    return [d.ref for d in docs]


class TestSharedLimit:
    def _three_files(self, tmp_path: Path, big: str) -> Path:
        cap = _capsule(tmp_path)
        small = 2
        for name in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl"):
            count = 20 if name == big else small
            text = "w" * (600 if name == big else 20)
            if name == "model-calls.jsonl":
                records = [{"gen_ai.request.messages": [{"content": text}]}] * count
            elif name == "tool-calls.jsonl":
                records = [{"tool_name": "t", "arguments": text}] * count
            else:
                records = [{"name": text}] * count
            _lines(cap / name, records)
        return cap

    @pytest.mark.parametrize(
        "big", ["model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl"]
    )
    def test_one_large_file_does_not_push_the_others_out(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, big: str
    ) -> None:
        monkeypatch.setenv(RUN_KB, "3")
        cap = self._three_files(tmp_path, big)

        docs, skipped = ci.extract_docs(cap, "r1")

        refs = _refs(docs)
        for name in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl"):
            if name != big:
                assert refs.count(name) == 2, name
        # what the small files left unused goes to the large one
        assert refs.count(big) == 4
        assert skipped == 16

    def test_document_count_is_shared(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(DOCS, "10")
        cap = self._three_files(tmp_path, "model-calls.jsonl")

        docs, skipped = ci.extract_docs(cap, "r1")

        refs = _refs(docs)
        assert (refs.count("tool-calls.jsonl"), refs.count("trace.jsonl")) == (2, 2)
        assert refs.count("model-calls.jsonl") == 5 and len(docs) == 10
        assert skipped == 15

    def test_documents_keep_the_stream_order(self, tmp_path: Path) -> None:
        cap = self._three_files(tmp_path, "model-calls.jsonl")

        docs, _ = ci.extract_docs(cap, "r1")

        assert list(dict.fromkeys(_refs(docs))) == [
            "model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "capsule.yaml",
        ]


class TestManifestLimit:
    @pytest.mark.parametrize(
        ("name", "value", "command"),
        [
            (MANIFEST_KB, "1", "c" * 3000),
            (LINE_VALUES, "80", ",".join("v" * 40)),
        ],
    )
    def test_manifest_over_a_limit_is_left_out_and_reported(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        name: str,
        value: str,
        command: str,
    ) -> None:
        monkeypatch.setenv(name, value)
        cap = _capsule(tmp_path, _model_line("recordword"), command=command)

        with caplog.at_level(logging.WARNING, logger=ci.__name__):
            docs, skipped = ci.extract_docs(cap, "r1")

        assert _refs(docs) == ["model-calls.jsonl"]
        assert skipped == 1
        assert any(MANIFEST_KB in r.getMessage() for r in caplog.records)

    def test_block_sequence_manifest_counts_its_lines(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(LINE_VALUES, "80")
        cap = _capsule(tmp_path, _model_line("recordword"))
        (cap / "capsule.yaml").write_text("tags:\n" + "- a\n" * 30)

        docs, skipped = ci.extract_docs(cap, "r1")

        assert _refs(docs) == ["model-calls.jsonl"] and skipped == 1


def _partial_and_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A registry holding a partly indexed run (``r1``) and a whole one (``r2``)."""
    from novafabric.registry.runs_cache import ensure_runs_cache, upsert_run
    from novafabric.registry.store import get_connection, init_schema

    monkeypatch.setenv(RUN_KB, "1")
    base = tmp_path / "capsules"
    base.mkdir()
    partial = _capsule(base, _model_line("keptword"), _model_line("x" * 5000 + " lostword"))
    whole = base / "r2"
    whole.mkdir()
    (whole / "capsule.yaml").write_text(yaml.dump({"run_id": "r2"}))
    (whole / "model-calls.jsonl").write_text(_model_line("wholeword"))
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    try:
        init_schema(conn)
        ensure_runs_cache(conn)
        for cap, status, created in (
            (partial, "failure", "2026-01-01T00:00:00Z"),
            (whole, "success", "2026-02-01T00:00:00Z"),
        ):
            upsert_run(conn, {"run_id": cap.name, "status": status, "created_at": created})
            ci.maybe_index_capsule(conn, cap, cap.name)
        conn.commit()
    finally:
        conn.close()
    return db


@requires_fts5
class TestPartlyIndexedRuns:
    def test_listed_within_the_search_filters(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        conn = sqlite3.connect(_partial_and_whole(tmp_path, monkeypatch))
        try:
            assert ci.partly_indexed_runs(conn) == ci.PartialRuns(1, ["r1"])
            assert ci.partly_indexed_runs(conn, status="success").total == 0
            assert ci.partly_indexed_runs(conn, since="2026-01-15").total == 0
            assert ci.partly_indexed_runs(conn, until="2026-01-15").total == 1
        finally:
            conn.close()

    @pytest.mark.parametrize(
        ("query", "first_line"),
        [("lostword", "No matches in the indexed text."), ("wholeword", "r2")],
    )
    def test_cli_search_says_results_are_incomplete(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str, first_line: str
    ) -> None:
        db = _partial_and_whole(tmp_path, monkeypatch)

        result = runner.invoke(app, ["search", query, "--db-path", str(db)])

        assert result.exit_code == 0
        assert result.output.startswith(first_line)
        assert "Results are incomplete: 1 run(s) are only partly indexed: r1" in result.output

    def test_cli_search_is_quiet_when_the_filters_leave_the_run_out(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _partial_and_whole(tmp_path, monkeypatch)

        result = runner.invoke(
            app, ["search", "lostword", "--status", "success", "--db-path", str(db)]
        )

        assert result.output.strip() == "No matches."

    def test_cli_json_carries_the_flag(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _partial_and_whole(tmp_path, monkeypatch)
        args = ["search", "lostword", "--json", "--db-path", str(db)]

        over = json.loads(runner.invoke(app, args).output)
        within = json.loads(runner.invoke(app, [*args, "--status", "success"]).output)

        assert over["incomplete"] is True
        assert over["partly_indexed"] == {"total": 1, "run_ids": ["r1"]}
        assert within["incomplete"] is False

    def test_cli_reindex_names_runs_it_did_not_read_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _partial_and_whole(tmp_path, monkeypatch)

        result = runner.invoke(
            app,
            ["search", "--reindex", "--db-path", str(db),
             "--capsule-dir", str(tmp_path / "capsules")],
        )

        assert "Reindexed 0 capsule(s)" in result.output
        assert "1 run(s) are only partly indexed: r1" in result.output
        assert "--reindex --all" in result.output

    @pytest.mark.parametrize("scope", ["content", "all"])
    def test_api_search_says_results_are_incomplete(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
    ) -> None:
        from fastapi.testclient import TestClient

        from novafabric.serve.app import create_app

        db = _partial_and_whole(tmp_path, monkeypatch)
        client = TestClient(create_app(
            token="t", capsule_dir=tmp_path / "capsules", db_path=db, static_dir=None
        ))
        headers = {"host": "127.0.0.1:4321", "Authorization": "Bearer t"}

        def get(**params: str) -> dict[str, object]:
            return client.get(
                "/api/runs/search", params={"scope": scope, **params}, headers=headers
            ).json()

        over = get(q="lostword")
        assert over["items"] == []
        assert over["incomplete"] is True
        assert over["partly_indexed"] == {"total": 1, "run_ids": ["r1"]}
        assert get(q="lostword", status="success")["incomplete"] is False
