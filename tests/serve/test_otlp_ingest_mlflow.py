"""The recorded MLflow exports, posted to the OTLP route as MLflow posts them."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app
from serve.test_otlp_split_traces import seal_profile  # noqa: F401 -- a fixture

pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp" / "mlflow"
TOKEN = "serve-token-" + "for-mlflow-tests"


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.delenv("NOVA_OTLP_SPLIT_TRACES", raising=False)
    path = tmp_path / "runs"
    path.mkdir()
    return path


@pytest.fixture
def client(base: Path, tmp_path: Path) -> TestClient:
    return TestClient(create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db"))


def _post(client: TestClient, body: bytes, token: str | None = TOKEN) -> tuple[int, dict]:
    headers = {"host": "127.0.0.1:4321", "content-type": "application/x-protobuf"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    answer = client.post("/api/otlp/v1/traces", content=body, headers=headers)
    return answer.status_code, answer.json()


def _files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_a_genai_export_is_an_imported_capsule_beside_an_unchanged_sealed_one(
    client: TestClient, base: Path, seal_profile: Path  # noqa: F811
) -> None:
    body = (FIXTURES / "genai-semconv.pb").read_bytes()
    assert b"CANARY" in body, "the recording holds content, so its absence below counts"
    _, first = _post(client, body)
    assert first["sealed"] is True
    sealed = _files(base / first["capsule_id"])

    # A second trace: the same spans under another trace id.
    trace_id = _trace_id(body)
    status, second = _post(client, body.replace(trace_id, bytes(reversed(trace_id))))

    assert (status, second["model_call_count"], second["tool_call_count"]) == (200, 1, 1)
    assert second["spans_skipped"] == 3
    assert second["capsule_id"] != first["capsule_id"]
    assert _files(base / first["capsule_id"]) == sealed

    manifest = yaml.safe_load((base / second["capsule_id"] / "capsule.yaml").read_text())
    assert manifest["capture_mode"] == "otel-import"
    assert manifest["metadata"]["capture_level"] == "ingested-otlp"
    assert not [name for name, held in _files(base).items() if b"CANARY" in held]


def _trace_id(body: bytes) -> bytes:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    spans = ExportTraceServiceRequest.FromString(body).resource_spans[0].scope_spans[0].spans
    return bytes(spans[0].trace_id)


def test_a_trace_sent_again_in_another_request_is_told_by_its_mlflow_id(
    client: TestClient, base: Path
) -> None:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    body = (FIXTURES / "genai-semconv.pb").read_bytes()
    _, first = _post(client, body)
    _, again = _post(client, body)
    assert (again["capsule_id"], again["received_again"]) == (first["capsule_id"], 1)

    # The same spans in another order are another request, so they make a second capsule.
    regrouped = ExportTraceServiceRequest.FromString(body)
    spans = regrouped.resource_spans[0].scope_spans[0].spans
    turned = list(reversed(spans))
    del spans[:]
    spans.extend(turned)
    _, second = _post(client, regrouped.SerializeToString())
    assert second["capsule_id"] != first["capsule_id"]

    wanted = {"trace_id": "tr-" + _trace_id(body).hex()}
    for made in (first, second):
        for name in ("model-calls.jsonl", "tool-calls.jsonl"):
            (line,) = (base / made["capsule_id"] / name).read_text("utf-8").splitlines()
            assert json.loads(line)["extensions"]["io.novafabric.mlflow"] == wanted


def test_the_default_export_writes_no_capsule_and_says_why(client: TestClient, base: Path) -> None:
    status, answer = _post(client, (FIXTURES / "mlflow-default.pb").read_bytes())

    assert (status, answer["capsule_id"], answer["spans_skipped"]) == (200, None, 5)
    assert "no OTel GenAI spans" in answer["note"]
    assert list(base.iterdir()) == []


@pytest.mark.parametrize("token", [None, "not-the-token"])
def test_an_export_without_the_token_writes_nothing(
    client: TestClient, base: Path, token: str | None
) -> None:
    status, answer = _post(client, (FIXTURES / "genai-semconv.pb").read_bytes(), token)

    assert status == 401
    assert "CANARY" not in json.dumps(answer)
    assert list(base.iterdir()) == []


def test_a_cut_off_export_is_refused_and_writes_nothing(client: TestClient, base: Path) -> None:
    body = (FIXTURES / "genai-semconv.pb").read_bytes()
    status, answer = _post(client, body[: len(body) // 2])

    assert status == 400
    assert "CANARY" not in json.dumps(answer)
    assert list(base.iterdir()) == []


_LIMIT = 16 * 1024 * 1024  # the documented one, not the constant the route reads


def _padded(size: int) -> bytes:
    """The recorded export at *size* bytes, with one field that OTLP does not define."""
    body = (FIXTURES / "genai-semconv.pb").read_bytes()
    room = size - len(body) - 6  # field 1000 as bytes: two bytes of tag, four of length
    length = bytes(((room >> shift) & 0x7F) | (0x80 if shift < 21 else 0) for shift in (0, 7, 14, 21))
    padded = body + b"\xc2\x3e" + length + b"x" * room
    assert len(padded) == size
    return padded


@pytest.mark.parametrize("sent", ["plain", "without a length", "gzip"])
def test_an_export_over_16_mib_is_refused_and_writes_nothing(
    client: TestClient, base: Path, sent: str
) -> None:
    body = _padded(_LIMIT + 1)
    headers = {
        "host": "127.0.0.1:4321",
        "content-type": "application/x-protobuf",
        "authorization": f"Bearer {TOKEN}",
    }
    if sent == "gzip":
        headers["content-encoding"] = "gzip"
        body = gzip.compress(body)
        assert len(body) < _LIMIT // 100, "small on the wire, so only the unpacked size is over"
    content = iter([body]) if sent == "without a length" else body
    answer = client.post("/api/otlp/v1/traces", content=content, headers=headers)

    assert answer.status_code == 413
    assert "CANARY" not in answer.text
    assert list(base.iterdir()) == []


def test_an_export_of_exactly_16_mib_is_imported(client: TestClient, base: Path) -> None:
    status, answer = _post(client, _padded(_LIMIT))

    assert (status, answer["model_call_count"], answer["tool_call_count"]) == (200, 1, 1)
    assert (base / answer["capsule_id"] / "capsule.yaml").is_file()
