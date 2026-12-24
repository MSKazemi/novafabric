"""The span emitter counts the record lines it leaves out, where it reports its result."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.interop import otlp_delivery, otlp_export
from novafabric.interop.otlp_delivery import deliver_capsule
from novafabric.interop.otlp_export import export_capsule
from novafabric.otel.genai_emitter import emit_spans

BROKEN = '{"tool_na\n'
#: Refused before a connection is made, so nothing leaves the test.
ENDPOINT = "http://127.0.0.1:9/v1/traces"


def _capsule(root: Path, **files: str) -> Path:
    capsule = root / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "R1"}))
    for name, text in files.items():
        (capsule / name).write_text(text)
    return capsule


def _bad(root: Path) -> Path:
    good = json.dumps({"tool_name": "search"}) + "\n"
    return _capsule(root, **{
        "model-calls.jsonl": BROKEN + "\n  \n",
        "tool-calls.jsonl": good + "[1]\n" + BROKEN,
        "trace.jsonl": BROKEN,
    })


def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: object, **_k: object) -> otlp_export._Reply:
        return otlp_export._Reply("unreachable", None)

    monkeypatch.setattr(otlp_export, "_post", refuse)
    monkeypatch.setattr(otlp_delivery, "_post", refuse)
    monkeypatch.setattr(httpx, "Client", None)


def test_every_line_that_is_not_a_record_is_counted_by_file(tmp_path: Path) -> None:
    capsule = _bad(tmp_path)
    skipped: dict[str, int] = {}
    spans = emit_spans(capsule, skipped=skipped)
    assert len(spans) == 2
    assert skipped == {"trace.jsonl": 1, "model-calls.jsonl": 1, "tool-calls.jsonl": 2}
    assert emit_spans(capsule) == spans, "the spans do not change"


def test_nothing_is_counted_when_every_line_was_read(tmp_path: Path) -> None:
    skipped: dict[str, int] = {}
    emit_spans(_capsule(tmp_path, **{"tool-calls.jsonl": '{"tool_name": "a"}\n'}), skipped=skipped)
    assert skipped == {}


def test_an_export_reports_the_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _offline(monkeypatch)
    result = export_capsule(_bad(tmp_path), ENDPOINT)
    assert (result.spans_sent, result.skipped_lines) == (2, 4)


def test_a_delivery_reports_the_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _offline(monkeypatch)
    result = deliver_capsule(
        _bad(tmp_path), ENDPOINT, allowed_hosts=["127.0.0.1"],
        receipt_dir=tmp_path / "receipts", max_attempts=1,
    )
    assert result.skipped_lines == 4


@pytest.mark.parametrize("broken", [True, False])
def test_capture_prints_the_number_beside_the_span_count(tmp_path: Path, broken: bool) -> None:
    agent = tmp_path / "agent.py"
    agent.write_text(
        "import os, sys\n"
        "path = os.path.join(os.environ['NOVAFABRIC_CAPSULE_DIR'], 'tool-calls.jsonl')\n"
        f"open(path, 'a').write({BROKEN * 2 if broken else ''!r})\n"
    )
    result = CliRunner().invoke(app, [
        "capture", "--emit-otel-genai", "--output-dir", str(tmp_path / "runs"),
        sys.executable, str(agent),
    ])
    printed = " ".join(result.output.split())
    assert "OTel GenAI spans:" in printed, result.output
    assert ("2 record lines could not be read and have no span" in printed) is broken
