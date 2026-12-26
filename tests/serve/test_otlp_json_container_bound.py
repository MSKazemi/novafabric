"""An OTLP body of too many objects or arrays is refused before it is parsed.

An empty item is three bytes of JSON and many times that once parsed, or two bytes of
protobuf and far more once decoded, so the 16 MiB body bound does not bound ingest.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.otel import genai_ingest  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp"
SIGNALS = {"traces": "resourceSpans", "logs": "resourceLogs"}
BOUND = 50


@pytest.fixture
def capsules(tmp_path: Path) -> Path:
    d = tmp_path / "runs"
    d.mkdir()
    return d


@pytest.fixture
def client(capsules: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_OTLP_LOG_DIR", str(tmp_path / "logs"))
    return TestClient(
        create_app(token=TOKEN, capsule_dir=capsules, db_path=tmp_path / "registry.db")
    )


def _post(client: TestClient, signal: str, body: bytes, media: str = "application/json") -> Any:
    return client.post(
        f"/api/otlp/v1/{signal}", content=body, headers={**AUTH, "content-type": media}
    )


def _count_parses(monkeypatch: pytest.MonkeyPatch, marker: str) -> list[int]:
    """Calls of ``json.loads`` on a document holding *marker* (others are left alone)."""
    seen: list[int] = []
    real = json.loads

    def loads(document: Any, *args: Any, **kwargs: Any) -> Any:
        text = document if isinstance(document, str) else bytes(document).decode("utf-8", "ignore")
        if marker in text:
            seen.append(len(text))
        return real(document, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads)
    return seen


@pytest.mark.parametrize("item", ["{}", "[]"])
@pytest.mark.parametrize("signal", sorted(SIGNALS))
def test_json_of_too_many_containers_is_refused_unparsed(
    client: TestClient,
    capsules: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal: str,
    item: str,
) -> None:
    monkeypatch.setattr(genai_ingest, "MAX_JSON_CONTAINERS", BOUND)
    body = f'{{"{SIGNALS[signal]}":[{",".join([item] * BOUND)}]}}'.encode()
    parsed = _count_parses(monkeypatch, SIGNALS[signal])

    resp = _post(client, signal, body)

    assert resp.status_code == 400, resp.text
    assert "more than 50 objects and arrays" in resp.json()["detail"]
    assert parsed == []
    assert list(capsules.iterdir()) == []


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32-le", "utf-8-sig"])
def test_the_count_holds_in_every_encoding_json_reads(
    monkeypatch: pytest.MonkeyPatch, encoding: str
) -> None:
    # In UTF-16 an escape is four bytes: counted as bytes, the quote closing this string
    # looks escaped and everything after it looks like text.
    monkeypatch.setattr(genai_ingest, "MAX_JSON_CONTAINERS", BOUND)
    body = ('{"a":"\\\\","b":[' + ",".join(["{}"] * BOUND) + ']}').encode(encoding)

    with pytest.raises(genai_ingest.OTLPIngestError, match="objects and arrays"):
        genai_ingest.load_otlp_json(body)


@pytest.mark.parametrize(
    "text",
    [
        "{[" * BOUND,
        'say "{[" twice ' * BOUND,
        "\\" + "{" * BOUND,
        "{" * BOUND + "\\",
        'line\nbreak "quoted" [' * BOUND,
    ],
)
def test_brackets_inside_a_string_are_not_counted(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    monkeypatch.setattr(genai_ingest, "MAX_JSON_CONTAINERS", BOUND)
    payload = {"resourceSpans": [{"name": text, text: []}]}

    assert genai_ingest.load_otlp_json(json.dumps(payload).encode()) == payload


def test_the_bound_is_on_the_whole_document(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'{"a":[{},{}],"b":{}}'  # five containers
    monkeypatch.setattr(genai_ingest, "MAX_JSON_CONTAINERS", 5)
    assert genai_ingest.load_otlp_json(body) == {"a": [{}, {}], "b": {}}
    monkeypatch.setattr(genai_ingest, "MAX_JSON_CONTAINERS", 4)
    with pytest.raises(genai_ingest.OTLPIngestError, match="more than 4"):
        genai_ingest.load_otlp_json(body)


@pytest.mark.parametrize("opening", ['"', '["', '{"a":"'])
def test_an_unterminated_string_of_quotes_is_read_once(
    monkeypatch: pytest.MonkeyPatch, opening: str
) -> None:
    # Restarting the search at every escaped quote would take hours here.
    monkeypatch.setattr(genai_ingest, "MAX_JSON_CONTAINERS", 0)
    body = (opening + '\\"' * 2_000_000 + "\\").encode()

    with pytest.raises(ValueError):
        genai_ingest.load_otlp_json(body)


def test_the_bound_is_above_what_a_full_body_of_real_attributes_holds() -> None:
    shortest = '{"intValue":"1"},'  # a list item with a value: the densest real shape
    assert genai_ingest.MAX_JSON_CONTAINERS > genai_ingest.MAX_OTLP_TRACES_BYTES // len(shortest)


def test_a_real_export_is_still_accepted(client: TestClient) -> None:
    body = (FIXTURES / "genai-traces-valid.json").read_bytes()
    assert _post(client, "traces", body).status_code == 200
    logs = (FIXTURES / "logs-valid.json").read_bytes()
    assert _post(client, "logs", logs).status_code == 200


@pytest.mark.parametrize("signal", sorted(SIGNALS))
def test_bad_json_is_still_invalid_json(client: TestClient, signal: str) -> None:
    resp = _post(client, signal, b"{nope")
    assert resp.status_code == 400
    assert "invalid JSON body" in resp.json()["detail"]


def _field(number: int, payload: bytes) -> bytes:
    """One length-delimited protobuf field."""
    out = bytearray([number << 3 | 2])
    size = len(payload)
    while size > 0x7F:
        out.append(size & 0x7F | 0x80)
        size >>= 7
    out.append(size)
    return bytes(out) + payload


# Field numbers are those of opentelemetry-proto's log messages.
LOG_WIRE = {
    "resource-blocks": lambda n: _field(1, b"") * n,
    "scope-blocks": lambda n: _field(1, _field(2, b"") * n),
    "records": lambda n: _field(1, _field(2, _field(2, b"") * n)),
    "attributes": lambda n: _field(1, _field(2, _field(2, _field(6, b"") * n))),
}


@pytest.mark.parametrize("shape", sorted(LOG_WIRE))
def test_protobuf_logs_of_too_many_elements_are_refused_undecoded(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    pytest.importorskip("opentelemetry.proto")
    from google.protobuf import json_format

    def decoded(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("decoded")

    monkeypatch.setattr(json_format, "MessageToDict", decoded)
    monkeypatch.setattr(genai_ingest, "MAX_ELEMENTS", BOUND)

    resp = _post(client, "logs", LOG_WIRE[shape](BOUND + 1), "application/x-protobuf")

    assert resp.status_code == 400, resp.text
    assert "more than 50 elements" in resp.json()["detail"]


def test_protobuf_logs_under_the_limit_are_decoded(client: TestClient) -> None:
    pytest.importorskip("opentelemetry.proto")
    resp = _post(client, "logs", LOG_WIRE["records"](3), "application/x-protobuf")
    assert resp.status_code == 200, resp.text
    assert resp.json()["records_stored"] == 3
