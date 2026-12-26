# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""``NOVA_OTLP_SPLIT_TRACES=1``: one capsule per trace on OTLP trace ingest (ADR-0344).

Acceptance criteria:

- With the setting off (the default) a request writes one capsule, as before;
  the response gains the additive ``capsules`` list with that one entry.
- With it on, spans are grouped by ``traceId``; spans without one form one
  group. Each group with a GenAI span gets its own capsule, holding no record of
  another group, and its status reasons are evaluated inside the group.
- ``capsule_id`` is the first written capsule's id, in order of each trace's
  first span; a response never names a capsule that was not written.
  totals cover the whole request; ``sealed`` is true only if every capsule is
  sealed; ``finalization_error`` is the first one.
- Above 32 traces the request is not split: one capsule, ``multiple_traces``.
- A capsule that could not be written is an entry with a null ``capsule_id`` and
  ``write_error``; the request is 200 if at least one was written, else 500.
- One content audit record per capsule.
- A request cannot switch splitting on.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from seal._tsa_pki import TokenSpec, TsaNode, make_tsa_cert, make_tsr  # noqa: E402
from seal._x509_pki import make_cert  # noqa: E402

from novafabric.otel import genai_ingest  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.trust._rfc3161 import _read_tlv  # noqa: E402

VALID_TOKEN = "test-token-1234567890abcdef"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}
SPLIT = "NOVA_OTLP_SPLIT_TRACES"


@pytest.fixture(autouse=True)
def _defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SPLIT, raising=False)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


@pytest.fixture
def split(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SPLIT, "1")


@pytest.fixture
def audit_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "dashboard-audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(path))
    return path


@pytest.fixture
def capsule_base(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def client(capsule_base: Path, tmp_path: Path, audit_file: Path) -> TestClient:
    app = create_app(token=VALID_TOKEN, capsule_dir=capsule_base, db_path=tmp_path / "r.db")
    return TestClient(app, raise_server_exceptions=False)


def _trace(n: int) -> str:
    return f"{n:032x}"


def _span(trace_id: str, span_id: int, model: str, **attrs: str) -> dict[str, Any]:
    attributes = {"gen_ai.operation.name": "chat", "gen_ai.request.model": model, **attrs}
    out: dict[str, Any] = {
        "name": f"chat {model}",
        "spanId": f"{span_id:016x}",
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": [
            {"key": k, "value": {"stringValue": v}} for k, v in attributes.items()
        ],
    }
    if trace_id:
        out["traceId"] = trace_id
    return out


def _http_span(trace_id: str, span_id: int) -> dict[str, Any]:
    return {
        "name": "GET /healthz",
        "traceId": trace_id,
        "spanId": f"{span_id:016x}",
        "attributes": [{"key": "http.request.method", "value": {"stringValue": "GET"}}],
    }


def _export(*spans: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": list(spans)}]}]}


def _two_traces() -> dict[str, Any]:
    """Two traces, interleaved: the second one's first span comes second."""
    return _export(
        _span(_trace(1), 1, "model-a"),
        _span(_trace(2), 2, "model-b"),
        _span(_trace(1), 3, "model-a"),
    )


def _post(client: TestClient, payload: Any, *, status: int = 200, query: str = "") -> Any:
    resp = client.post(f"/api/otlp/v1/traces{query}", json=payload, headers=AUTH_HEADERS)
    assert resp.status_code == status, resp.text
    return resp.json() if status == 200 else resp


def _models(capsule: Path) -> list[str]:
    lines = (capsule / "model-calls.jsonl").read_text().splitlines()
    return [json.loads(line)["gen_ai.request.model"] for line in lines]


def _manifest(capsule: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
    return loaded


def _written(capsule_base: Path) -> list[Path]:
    return sorted(p for p in capsule_base.iterdir() if (p / "capsule.yaml").is_file())


# ── setting off (default) ────────────────────────────────────────────────────


@pytest.mark.parametrize("value", [None, "", "0", "false"])
def test_without_the_setting_two_traces_are_one_capsule(
    client: TestClient,
    capsule_base: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: str | None,
) -> None:
    if value is not None:
        monkeypatch.setenv(SPLIT, value)
    body = _post(client, _two_traces())
    [capsule] = _written(capsule_base)
    assert body["capsule_id"] == capsule.name
    assert body["model_call_count"] == 3
    assert body["capsules"] == [{
        "capsule_id": capsule.name,
        "status": "partial",
        "status_reasons": ["multiple_traces"],
        "model_call_count": 3,
        "tool_call_count": 0,
        "sealed": False,
    }]


def test_a_repeated_span_is_one_call_and_a_contradicting_one_is_warned_about(
    client: TestClient, capsule_base: Path, caplog: pytest.LogCaptureFixture
) -> None:
    span = _span(_trace(1), 1, "model-a")
    body = _post(client, _export(span, span))
    assert (body["model_call_count"], body["capsules"][0]["status"]) == (1, "success")
    assert "one span id" not in caplog.text

    body = _post(client, _export(span, _span(_trace(1), 1, "model-b")))
    [entry] = body["capsules"]
    assert (body["model_call_count"], entry["status"]) == (2, "partial")
    assert entry["status_reasons"] == ["duplicate_span_id"]
    assert f"capsule {entry['capsule_id']} holds different spans with one span id" in caplog.text


def test_a_request_cannot_switch_splitting_on(
    client: TestClient, capsule_base: Path
) -> None:
    body = _post(client, _two_traces(), query="?split_traces=1&NOVA_OTLP_SPLIT_TRACES=1")
    assert len(body["capsules"]) == 1
    assert len(_written(capsule_base)) == 1


# ── setting on ───────────────────────────────────────────────────────────────


def test_two_traces_give_two_capsules_and_no_record_crosses(
    client: TestClient, capsule_base: Path, split: None
) -> None:
    body = _post(client, _two_traces())
    first, second = body["capsules"]
    assert len(_written(capsule_base)) == 2
    assert _models(capsule_base / first["capsule_id"]) == ["model-a", "model-a"]
    assert _models(capsule_base / second["capsule_id"]) == ["model-b"]
    assert body["capsule_id"] == first["capsule_id"]
    assert (body["spans_ingested"], body["spans_skipped"]) == (3, 0)
    assert (body["model_call_count"], body["tool_call_count"]) == (3, 0)
    assert body["sealed"] is False
    for entry, count in ((first, 2), (second, 1)):
        assert entry["status"] == "success"
        assert entry["status_reasons"] == []
        assert entry["model_call_count"] == count
        manifest = _manifest(capsule_base / entry["capsule_id"])
        assert manifest["status"] == "success"
        assert manifest["metadata"]["otlp.spans_seen"] == str(count)


def test_spans_without_a_trace_id_form_one_group(
    client: TestClient, capsule_base: Path, split: None
) -> None:
    body = _post(client, _export(
        _span("", 1, "loose-1"),
        _span(_trace(1), 2, "model-a"),
        _span("0" * 32, 3, "loose-2"),  # an all-zero id is not a trace id
    ))
    loose, traced = body["capsules"]
    assert _models(capsule_base / loose["capsule_id"]) == ["loose-1", "loose-2"]
    assert _models(capsule_base / traced["capsule_id"]) == ["model-a"]


def test_a_trace_without_a_genai_span_gets_no_capsule_and_is_counted(
    client: TestClient, capsule_base: Path, split: None
) -> None:
    body = _post(client, _export(
        _http_span(_trace(9), 1), _span(_trace(1), 2, "model-a"), _http_span(_trace(1), 3),
    ))
    assert len(body["capsules"]) == 1
    assert len(_written(capsule_base)) == 1
    assert (body["spans_ingested"], body["spans_skipped"]) == (1, 2)


def test_no_genai_span_at_all_writes_nothing(
    client: TestClient, capsule_base: Path, split: None
) -> None:
    body = _post(client, _export(_http_span(_trace(1), 1), _http_span(_trace(2), 2)))
    assert body["capsule_id"] is None
    assert body["spans_skipped"] == 2
    assert "capsules" not in body
    assert list(capsule_base.iterdir()) == []


def test_status_reasons_are_evaluated_inside_each_trace(
    client: TestClient, capsule_base: Path, split: None
) -> None:
    orphan = _span(_trace(1), 1, "orphan")
    orphan["parentSpanId"] = "f" * 16
    body = _post(client, _export(
        orphan,
        _span(_trace(2), 2, "clean"),
        _span(_trace(3), 3, "s1", **{"session.id": "one"}),
        _span(_trace(3), 4, "s2", **{"session.id": "two"}),
    ))
    assert [e["status_reasons"] for e in body["capsules"]] == [
        ["parent_span_missing"], [], ["multiple_sessions"],
    ]
    assert [e["status"] for e in body["capsules"]] == ["partial", "success", "partial"]


@pytest.mark.parametrize(("traces", "capsules"), [(32, 32), (33, 1)])
def test_at_most_32_traces_are_split(
    client: TestClient, capsule_base: Path, split: None, traces: int, capsules: int
) -> None:
    body = _post(client, _export(*[_span(_trace(n), n, f"m{n}") for n in range(1, traces + 1)]))
    assert len(body["capsules"]) == capsules
    assert len(_written(capsule_base)) == capsules
    assert body["model_call_count"] == traces
    reasons = [] if capsules > 1 else ["multiple_traces"]
    assert body["capsules"][0]["status_reasons"] == reasons


def test_a_protobuf_body_is_split_too(
    client: TestClient, capsule_base: Path, split: None
) -> None:
    service = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    req = service.ExportTraceServiceRequest()
    spans = req.resource_spans.add().scope_spans.add().spans
    for n in (1, 2):
        span = spans.add()
        span.trace_id = bytes.fromhex(_trace(n))
        span.span_id = n.to_bytes(8, "big")
        kv = span.attributes.add()
        kv.key = "gen_ai.request.model"
        kv.value.string_value = f"m{n}"
    resp = client.post(
        "/api/otlp/v1/traces",
        content=req.SerializeToString(),
        headers={**AUTH_HEADERS, "content-type": "application/x-protobuf"},
    )
    assert resp.status_code == 200, resp.text
    assert [_models(capsule_base / e["capsule_id"]) for e in resp.json()["capsules"]] == [
        ["m1"], ["m2"],
    ]


# ── sealing ──────────────────────────────────────────────────────────────────


@pytest.fixture
def seal_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "seal.key"
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "OTLP-Split-Seal-Test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "seal.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    config = tmp_path / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {key_path}\ncert_path: {cert_path}\n"
        f"tsa_url: \nmerkle_db: {tmp_path / 'merkle.db'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
    return config


def test_every_split_capsule_is_sealed_and_verifies(
    client: TestClient, capsule_base: Path, split: None, seal_profile: Path
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app as cli_app

    body = _post(client, _two_traces())
    assert body["sealed"] is True
    assert [e["sealed"] for e in body["capsules"]] == [True, True]
    for entry in body["capsules"]:
        run = CliRunner().invoke(cli_app, [
            "verify", str(capsule_base / entry["capsule_id"]),
            "--seal-config", str(seal_profile),
        ])
        assert run.exit_code == 0, run.output


def test_one_unsealed_capsule_makes_sealed_false_and_the_first_error_is_reported(
    client: TestClient,
    capsule_base: Path,
    split: None,
    seal_profile: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.capture import finalize as finalize_mod

    real = finalize_mod.evidence_digests
    calls: list[Path] = []

    def _fail_after_the_first(capsule_dir: Path) -> Any:
        calls.append(capsule_dir)
        if len(calls) > 1:
            raise RuntimeError(f"disk on fire {len(calls)}")
        return real(capsule_dir)

    monkeypatch.setattr(finalize_mod, "evidence_digests", _fail_after_the_first)
    body = _post(client, _export(*[_span(_trace(n), n, f"m{n}") for n in (1, 2, 3)]))
    assert body["sealed"] is False
    assert [e["sealed"] for e in body["capsules"]] == [True, False, False]
    assert body["finalization_error"].startswith(
        f"finalizing capsule {body['capsules'][1]['capsule_id']} failed"
    )


# ── timestamp authority requests ─────────────────────────────────────────────


@dataclass
class _FakeTsa:
    """An RFC 3161 authority on loopback that signs a real token per request."""

    ca_pem: Path
    node: TsaNode
    url: str = ""
    imprints: list[bytes] = field(default_factory=list)

    def answer(self, query: bytes) -> bytes:
        # TimeStampReq: version, messageImprint {algorithm, digest}, nonce, certReq.
        _, body, _ = _read_tlv(query, 0)
        _, _, pos = _read_tlv(body, 0)
        _, imprint, pos = _read_tlv(body, pos)
        _, nonce, _ = _read_tlv(body, pos)
        _, _, digest_at = _read_tlv(imprint, 0)
        _, digest, _ = _read_tlv(imprint, digest_at)
        self.imprints.append(digest)
        return make_tsr(self.node, TokenSpec(digest=digest, nonce=int.from_bytes(nonce, "big")))


@pytest.fixture
def tsa(seal_profile: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_FakeTsa]:
    """*seal_profile*, with ``tsa_url`` naming a fake authority on loopback."""
    root = make_cert("otlp-split-tsa-root", issuer=None, ca=True)
    ca_pem = tmp_path / "tsa-ca.pem"
    ca_pem.write_bytes(root.cert_pem)
    fake = _FakeTsa(ca_pem=ca_pem, node=make_tsa_cert(root))

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            reply = fake.answer(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Type", "application/timestamp-reply")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    fake.url = f"http://127.0.0.1:{server.server_address[1]}/tsr"
    # httpx honours the proxy variables; the request must stay on this machine.
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    seal_profile.write_text(
        seal_profile.read_text().replace("tsa_url: \n", f"tsa_url: {fake.url}\n")
    )
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize(("setting", "capsules"), [("0", 1), ("1", 3)])
def test_each_sealed_capsule_asks_the_timestamp_authority_once(
    client: TestClient,
    capsule_base: Path,
    monkeypatch: pytest.MonkeyPatch,
    seal_profile: Path,
    tsa: _FakeTsa,
    setting: str,
    capsules: int,
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app as cli_app

    monkeypatch.setenv(SPLIT, setting)
    body = _post(client, _export(*[_span(_trace(n), n, f"m{n}") for n in (1, 2, 3)]))
    assert [e["sealed"] for e in body["capsules"]] == [True] * capsules
    seals = [capsule_base / e["capsule_id"] / ".seal" for e in body["capsules"]]
    # One request per capsule, each over that capsule's own envelope.
    assert tsa.imprints == [
        hashlib.sha256((seal / "manifest.dsse").read_bytes()).digest() for seal in seals
    ]
    for seal in seals:
        run = CliRunner().invoke(cli_app, [
            "verify", str(seal.parent),
            "--seal-config", str(seal_profile),
            "--tsa-ca-bundle", str(tsa.ca_pem),
        ])
        assert run.exit_code == 0, run.output


# ── failed writes ────────────────────────────────────────────────────────────


def _fail_writes(monkeypatch: pytest.MonkeyPatch, *, failing: set[int]) -> None:
    """Make the n-th capsule write (from 1) raise, for every n in *failing*."""
    real = genai_ingest.write_ingest_capsule_finalized
    calls: list[int] = []

    def _write(result: Any, base_dir: Path, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) in failing:
            raise OSError("no space left: SYNTHETIC-DETAIL")
        return real(result, base_dir, **kwargs)

    monkeypatch.setattr(genai_ingest, "write_ingest_capsule_finalized", _write)


def test_a_failed_second_write_keeps_the_others_and_answers_200(
    client: TestClient,
    capsule_base: Path,
    split: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fail_writes(monkeypatch, failing={2})
    payload = _export(*[_span(_trace(n), n, f"m{n}") for n in (1, 2, 3)])
    body = _post(client, payload)
    first, second, third = body["capsules"]
    assert second == {"capsule_id": None, "write_error": "capsule write failed"}
    assert {p.name for p in _written(capsule_base)} == {
        first["capsule_id"], third["capsule_id"]
    }
    assert body["capsule_id"] == first["capsule_id"]
    assert body["sealed"] is False
    assert (body["spans_ingested"], body["model_call_count"]) == (2, 2)
    assert "SYNTHETIC-DETAIL" not in json.dumps(body)


def test_spans_of_an_unwritten_capsule_are_reported_rejected(
    client: TestClient, split: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stock exporter reads ``partialSuccess``, not ``capsules[].write_error``."""
    clean, failing = (
        _export(*[_span(_trace(n), n, f"m{n}") for n in numbers])
        for numbers in ((1, 2, 3), (4, 5, 6))
    )
    assert "partialSuccess" not in _post(client, clean)
    _fail_writes(monkeypatch, failing={2})
    assert _post(client, failing)["partialSuccess"] == {
        "rejectedSpans": 1,
        "errorMessage": "1 of 3 capsules could not be written",
    }


def test_a_failed_first_write_is_never_named(
    client: TestClient,
    capsule_base: Path,
    split: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempted: list[str] = []
    real = genai_ingest.write_ingest_capsule_finalized

    def _write(result: Any, base_dir: Path, **kwargs: Any) -> Any:
        attempted.append(kwargs["run_id"])
        if len(attempted) == 1:
            raise OSError("no space left")
        return real(result, base_dir, **kwargs)

    monkeypatch.setattr(genai_ingest, "write_ingest_capsule_finalized", _write)
    body = _post(client, _two_traces())
    failed, written = body["capsules"]
    assert failed["capsule_id"] is None
    assert body["capsule_id"] == written["capsule_id"] == attempted[1]
    assert [p.name for p in _written(capsule_base)] == [attempted[1]]
    assert attempted[0] not in json.dumps(body)


@pytest.mark.parametrize("setting", ["1", "0"])
def test_when_no_capsule_can_be_written_the_request_is_500(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    monkeypatch.setenv(SPLIT, setting)
    _fail_writes(monkeypatch, failing={1, 2})
    resp = _post(client, _two_traces(), status=500)
    assert "SYNTHETIC-DETAIL" not in resp.text


# ── content audit (ADR-0326) ─────────────────────────────────────────────────


def test_each_capsule_has_its_own_content_audit_record(
    client: TestClient,
    split: None,
    audit_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.serve.otlp_content_audit import CONTENT_STORED_ACTION

    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    _fail_writes(monkeypatch, failing={2})
    body = _post(client, _two_traces())
    records = [json.loads(line) for line in audit_file.read_text().splitlines() if line]
    records = [r for r in records if r.get("action") == CONTENT_STORED_ACTION]
    # The audit log keeps the attempted id (records may be on disk); the response
    # names only what was written.
    written_id, failed_id = (r["args"]["capsule_id"] for r in records)
    assert [e["capsule_id"] for e in body["capsules"]] == [written_id, None]
    assert failed_id and failed_id != written_id
    assert [r["args"]["model_call_count"] for r in records] == [2, 1]
    assert [r["result"] for r in records] == ["ok", "error"]
