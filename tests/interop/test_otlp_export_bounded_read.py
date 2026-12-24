"""The OTLP export holds what its spans need, however large the record streams are.

It read every stream whole, prompts and results included, before it counted the spans.
"""

from __future__ import annotations

import json
import tracemalloc
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.interop import otlp_delivery, otlp_export
from novafabric.interop.otlp_delivery import deliver_capsule
from novafabric.interop.otlp_export import OtlpExportError, build_trace_request, export_capsule
from novafabric.otel import genai_emitter

MIB = 1024 * 1024
#: Refused before a connection is made, so nothing leaves the test.
ENDPOINT = "http://127.0.0.1:9/v1/traces"


def _capsule(root: Path, **streams: list[dict[str, Any]]) -> Path:
    capsule = root / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "R1"}))
    for name, records in streams.items():
        with (capsule / f"{name.replace('_', '-')}.jsonl").open("w") as out:
            out.writelines(json.dumps(record) + "\n" for record in records)
    return capsule


def _names(request: dict[str, Any]) -> list[str]:
    return [s["name"] for s in request["resourceSpans"][0]["scopeSpans"][0]["spans"]]


def _tools(count: int) -> list[dict[str, Any]]:
    return [{"tool_name": f"t{i}"} for i in range(count)]


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """The bodies that would have been sent; nothing is."""
    bodies: list[bytes] = []

    def post(_url: str, _headers: object, body: bytes, _timeout: float) -> otlp_export._Reply:
        bodies.append(body)
        return otlp_export._Reply("accepted", 200)

    monkeypatch.setattr(otlp_export, "_post", post)
    monkeypatch.setattr(otlp_delivery, "_post", post)
    return bodies


@pytest.mark.parametrize(
    ("stream", "content"),
    [
        ("model_calls", "gen_ai.request.messages"),
        ("tool_calls", "result"),
        ("trace", "attributes"),
    ],
)
def test_the_content_of_a_stream_is_not_held(tmp_path: Path, stream: str, content: str) -> None:
    base = {"span_id": "s", "parent_span_id": "p", "tool_name": "t", "gen_ai.request.model": "m"}
    capsule = _capsule(tmp_path, **{stream: [base | {content: "x" * MIB}] * 40})
    build_trace_request(capsule)  # imports and caches are not the stream's

    tracemalloc.start()
    try:
        spans = _names(build_trace_request(capsule))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert len(spans) == (1 if stream == "trace" else 41)
    # One line is held in several forms, and the reader may reserve MAX_LINE_BYTES.
    assert peak < 30 * MIB, f"{peak / MIB:.0f} MiB held for a stream of 40 MiB"


@pytest.mark.parametrize("stream", ["tool_calls", "model_calls", "trace"])
def test_a_line_over_the_limit_is_left_out_and_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[bytes], stream: str
) -> None:
    monkeypatch.setattr(otlp_export, "MAX_LINE_BYTES", 500)
    records: list[dict[str, Any]] = [{"tool_name": n, "gen_ai.request.model": n} for n in "abc"]
    records[1]["result"] = "x" * 5000
    capsule = _capsule(tmp_path, **{stream: records})

    result = export_capsule(capsule, ENDPOINT)
    delivered = deliver_capsule(
        capsule, ENDPOINT, allowed_hosts=["127.0.0.1"], receipt_dir=tmp_path / "r"
    )

    assert (result.skipped_lines, delivered.skipped_lines) == (1, 1)
    verb = {"tool_calls": "execute_tool", "model_calls": "chat"}.get(stream)
    expected = [f"{verb} a", f"{verb} c"] if verb else []
    assert _names(json.loads(sent[0]))[1:] == expected


def test_a_line_of_exactly_the_limit_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[bytes]
) -> None:
    capsule = _capsule(tmp_path, tool_calls=_tools(2))
    size = len((capsule / "tool-calls.jsonl").read_bytes().splitlines()[0])
    for limit, skipped in ((size, 0), (size - 1, 2)):
        monkeypatch.setattr(otlp_export, "MAX_LINE_BYTES", limit)
        assert export_capsule(capsule, ENDPOINT).skipped_lines == skipped
        # The last line of a file may have no line end.
        path = capsule / "tool-calls.jsonl"
        path.write_bytes(path.read_bytes().rstrip(b"\n"))
        assert export_capsule(capsule, ENDPOINT).skipped_lines == skipped


def test_reading_stops_at_the_span_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[bytes]
) -> None:
    monkeypatch.setattr(otlp_export, "MAX_SPANS", 5)
    parsed: list[str] = []
    real = json.loads

    def counting(text: str) -> Any:
        parsed.append(text)
        return real(text)

    capsule = _capsule(tmp_path, tool_calls=_tools(4))
    assert export_capsule(capsule, ENDPOINT).spans_sent == 5
    (tmp_path / "many").mkdir()
    capsule = _capsule(tmp_path / "many", tool_calls=_tools(1000))
    monkeypatch.setattr(genai_emitter.json, "loads", counting)
    with pytest.raises(OtlpExportError, match="more than 5 spans.*nothing was exported"):
        export_capsule(capsule, ENDPOINT)
    assert (len(parsed), len(sent)) == (5, 1)


def test_the_spans_above_a_call_count_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[bytes]
) -> None:
    monkeypatch.setattr(otlp_export, "MAX_SPANS", 5)
    trace = [{"span_id": f"s{i}", "parent_span_id": f"s{i + 1}"} for i in range(50)]
    call = {"tool_name": "t", "parent_span_id": "s47"}
    assert export_capsule(
        _capsule(tmp_path, trace=trace, tool_calls=[call]), ENDPOINT
    ).spans_sent == 5
    (tmp_path / "deep").mkdir()
    deep = _capsule(tmp_path / "deep", trace=trace, tool_calls=[call | {"parent_span_id": "s0"}])
    with pytest.raises(OtlpExportError, match="more than 5 spans"):
        export_capsule(deep, ENDPOINT)


@pytest.mark.parametrize("stream", ["trace", "model_calls", "tool_calls"])
def test_records_that_need_too_much_memory_are_refused_by_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[bytes], stream: str
) -> None:
    monkeypatch.setattr(otlp_export, "MAX_HELD_BYTES", 20_000)
    few = {"span_id": "s", "parent_span_id": "p", "name": "n", "tool_name": "t"}
    assert export_capsule(_capsule(tmp_path, **{stream: [few] * 3}), ENDPOINT).status == "accepted"
    (tmp_path / "many").mkdir()
    capsule = _capsule(tmp_path / "many", **{stream: [few] * 2000})
    file = f"{stream.replace('_', '-')}.jsonl"
    with pytest.raises(OtlpExportError, match=f"{file}.*nothing was exported"):
        export_capsule(capsule, ENDPOINT)
    assert len(sent) == 1
