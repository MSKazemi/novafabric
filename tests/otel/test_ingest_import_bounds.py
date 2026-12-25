"""The bounds of the Python OTLP import, and what the capsule says it left out."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel import genai_ingest
from novafabric.otel.content_gate import MAX_NAME_CHARS
from novafabric.otel.genai_ingest import (
    MAX_OTLP_TRACES_BYTES,
    OTLPIngestError,
    ingest_otlp_json,
    write_ingest_capsule,
)

#: Built from two pieces: push protection reads a literal as a real token.
TOKEN = "ghp_" + "a1B2" * 9


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


def _payload(*spans: list[str]) -> dict[str, Any]:
    """One model span per list, carrying that list's keys beside the model name."""
    return {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "a"}}]},
        "scopeSpans": [{"scope": {"name": "s", "version": "1"}, "spans": [
            {
                "name": "chat",
                "traceId": "ab" * 16,
                "spanId": f"{number:016x}",
                "startTimeUnixNano": "1700000000000000000",
                "endTimeUnixNano": "1700000001000000000",
                "attributes": [
                    {"key": key, "value": {"stringValue": "v"}}
                    for key in ["gen_ai.request.model", *keys]
                ],
            }
            for number, keys in enumerate(spans, 1)
        ]}],
    }]}


def _metadata(tmp_path: Path, *spans: list[str]) -> dict[str, Any]:
    capsule = write_ingest_capsule(ingest_otlp_json(_payload(*spans)), tmp_path / "runs")
    return yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))["metadata"]


# ── size bound ───────────────────────────────────────────────────────────────


def test_an_export_file_at_the_limit_is_read(tmp_path: Path) -> None:
    export = tmp_path / "export.json"
    export.write_bytes(json.dumps(_payload([])).encode())

    data = genai_ingest.read_otlp_export(export, max_bytes=export.stat().st_size)

    assert data == export.read_bytes()


def test_an_export_file_over_the_limit_is_refused(tmp_path: Path) -> None:
    export = tmp_path / "export.json"
    export.write_bytes(b"x" * 101)

    with pytest.raises(OTLPIngestError, match="export.json: larger than 100 bytes.*max_bytes"):
        genai_ingest.read_otlp_export(export, max_bytes=100)


def test_the_default_limit_is_the_route_s(tmp_path: Path) -> None:
    export = tmp_path / "export.json"
    export.write_bytes(b" " * (MAX_OTLP_TRACES_BYTES + 1))

    with pytest.raises(OTLPIngestError, match=f"larger than {MAX_OTLP_TRACES_BYTES} bytes"):
        genai_ingest.read_otlp_export(export)


@pytest.mark.skipif(not Path("/dev/zero").exists(), reason="needs an endless file")
def test_a_source_without_an_end_is_read_no_further_than_the_limit() -> None:
    with pytest.raises(OTLPIngestError, match="larger than 4096 bytes"):
        genai_ingest.read_otlp_export(Path("/dev/zero"), max_bytes=4096)


@pytest.mark.parametrize(
    "ingest", [genai_ingest.ingest_otlp_protobuf, genai_ingest.ingest_otlp_protobuf_by_trace]
)
def test_protobuf_over_the_limit_is_refused_before_it_is_decoded(ingest: Any) -> None:
    # Not protobuf at all: a decode would say "not a decodable", not "larger than".
    data = b"\xff" * (MAX_OTLP_TRACES_BYTES + 1)

    with pytest.raises(OTLPIngestError, match=f"larger than {MAX_OTLP_TRACES_BYTES} bytes"):
        ingest(data)


@pytest.mark.parametrize(
    "ingest", [genai_ingest.ingest_otlp_protobuf, genai_ingest.ingest_otlp_protobuf_by_trace]
)
def test_the_caller_can_set_the_protobuf_limit(ingest: Any) -> None:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")

    with pytest.raises(OTLPIngestError, match="larger than 3 bytes"):
        ingest(b"\xff" * 4, max_bytes=3)
    with pytest.raises(OTLPIngestError, match="not a decodable"):
        ingest(b"\xff" * 4, max_bytes=4)


# ── what was left out ────────────────────────────────────────────────────────


def test_the_capsule_counts_and_names_the_attributes_left_out(tmp_path: Path) -> None:
    metadata = _metadata(tmp_path, ["server.address", "http.method"], ["server.address"])

    assert metadata["otlp.attributes_dropped"] == "3"
    assert json.loads(metadata["otlp.dropped_attribute_keys"]) == [
        "http.method",
        "server.address",
    ]


def test_a_capsule_with_nothing_left_out_says_nothing_about_it(tmp_path: Path) -> None:
    metadata = _metadata(tmp_path, [])

    assert "otlp.attributes_dropped" not in metadata
    assert "otlp.dropped_attribute_keys" not in metadata


def test_a_secret_in_a_left_out_key_is_not_written(tmp_path: Path) -> None:
    metadata = _metadata(tmp_path, [f"header.{TOKEN}"])

    assert metadata["otlp.attributes_dropped"] == "1"
    assert TOKEN not in metadata["otlp.dropped_attribute_keys"]
    assert "header." in metadata["otlp.dropped_attribute_keys"]


def test_a_long_key_is_cut_and_a_very_long_one_is_withheld(tmp_path: Path) -> None:
    metadata = _metadata(tmp_path, ["a." + "k" * 400, "b." + "k" * 5000])

    cut, withheld = json.loads(metadata["otlp.dropped_attribute_keys"])
    assert len(cut) == MAX_NAME_CHARS and cut.endswith("…")
    assert withheld == "[withheld: 5002 characters]"
    assert metadata["otlp.names_withheld"] == "1"


def test_the_list_of_left_out_keys_is_bounded(tmp_path: Path) -> None:
    keys = [f"k.{number:03d}" for number in range(100)]

    metadata = _metadata(tmp_path, keys)

    listed = json.loads(metadata["otlp.dropped_attribute_keys"])
    assert metadata["otlp.attributes_dropped"] == "100"
    assert len(listed) == genai_ingest.MAX_DROPPED_KEYS
    assert listed[:2] == ["k.000", "k.001"]
    assert listed[-1] == f"and {100 - (genai_ingest.MAX_DROPPED_KEYS - 1)} more"


def test_the_python_result_still_holds_every_left_out_key_as_sent() -> None:
    keys = [f"k.{number:03d}" for number in range(100)] + [f"header.{TOKEN}"]

    result = ingest_otlp_json(_payload(keys))

    # The body of this token is a run of hex digits: a key with an identifier is searched
    # for secrets before the identifier is masked, so the token goes whole.
    assert result.dropped_keys == sorted([*keys[:-1], "header.[REDACTED:github-token]"])


def test_several_results_list_a_shared_key_once() -> None:
    first = ingest_otlp_json(_payload(["a.one", "a.shared"]))
    second = ingest_otlp_json(_payload(["a.shared", "a.two"]))

    assert genai_ingest.dropped_keys_listed([first, second]) == ["a.one", "a.shared", "a.two"]


@pytest.mark.parametrize("limit", [-2, -1, 0])
def test_a_limit_below_one_byte_reads_no_file_whole(tmp_path: Path, limit: int) -> None:
    export = tmp_path / "export.json"
    export.write_bytes(b"{}")

    with pytest.raises(OTLPIngestError, match="larger than"):
        genai_ingest.read_otlp_export(export, max_bytes=limit)


def test_a_python_caller_can_list_any_keys_as_the_response_does() -> None:
    keys = [f"gen_ai.{TOKEN}", "gen_ai.plain", "gen_ai.plain"]

    listed = genai_ingest.attribute_keys_listed(keys)

    assert len(listed) == 2 and TOKEN not in "".join(listed)
    assert listed[-1] == "gen_ai.plain"
