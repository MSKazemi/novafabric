"""What ``POST /api/otlp/v1/traces`` makes of claims about identity (ADR-0344).

A trace id, a span link and an attribute that names a run are the sender's words. None of
them joins an import to a capsule that is already there, and none changes that capsule.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "serve-token-" + "for-identity-tests"
OTHER_TOKEN = "issued-token-" + "of-another-sender"
SPLIT = "NOVA_OTLP_SPLIT_TRACES"
TRACE, FOREIGN = "ab" * 16, "cd" * 16
ROOT, CHILD = "0a" * 8, "0b" * 8
Post = Callable[..., Any]


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(SPLIT, raising=False)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    path = tmp_path / "runs"
    path.mkdir()
    return path


def _protobuf(payload: dict[str, Any]) -> bytes:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    from google.protobuf.json_format import ParseDict
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    def encoded(value: Any) -> Any:
        """OTLP/JSON writes ids as hex, protobuf's own JSON as base64."""
        if isinstance(value, list):
            return [encoded(item) for item in value]
        if not isinstance(value, dict):
            return value
        return {
            key: base64.b64encode(bytes.fromhex(item)).decode()
            if key in ("traceId", "spanId", "parentSpanId")
            else encoded(item)
            for key, item in value.items()
        }

    return bytes(ParseDict(encoded(payload), ExportTraceServiceRequest()).SerializeToString())


@pytest.fixture(params=["json", "protobuf"])
def post(request: pytest.FixtureRequest, base: Path, tmp_path: Path) -> Post:
    app = create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db")
    client = TestClient(app, raise_server_exceptions=False)
    binary = request.param == "protobuf"

    def send(
        *spans: dict[str, Any], token: str = TOKEN, resource: list[dict[str, Any]] | None = None
    ) -> Any:
        payload = {"resourceSpans": [{
            "resource": {"attributes": resource or []},
            "scopeSpans": [{"scope": {"name": "test"}, "spans": list(spans)}],
        }]}
        response = client.post(
            "/api/otlp/v1/traces",
            content=_protobuf(payload) if binary else json.dumps(payload).encode(),
            headers={
                "Host": "127.0.0.1:4321",
                "Authorization": f"Bearer {token}",
                "Content-Type": f"application/{'x-protobuf' if binary else 'json'}",
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    return send


def _attribute(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def _span(
    span_id: str, model: str = "m", *, trace: str = TRACE, parent: str = "", **more: Any
) -> dict[str, Any]:
    span = {
        "name": "chat", "traceId": trace, "spanId": span_id,
        "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001000000000",
        "attributes": [
            _attribute("gen_ai.operation.name", "chat"), _attribute("gen_ai.request.model", model),
        ],
        **more,
    }
    return {**span, "parentSpanId": parent} if parent else span


def _files(capsule: Path) -> dict[str, bytes]:
    return {str(p.relative_to(capsule)): p.read_bytes() for p in capsule.rglob("*") if p.is_file()}


def _manifest(capsule: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
    return loaded


def _records(capsule: Path, name: str = "model-calls.jsonl") -> list[dict[str, Any]]:
    return [json.loads(line) for line in (capsule / name).read_text().splitlines()]


def _models(capsule: Path) -> list[str]:
    return [record["gen_ai.request.model"] for record in _records(capsule)]


# ── one trace in several requests ────────────────────────────────────────────


def test_one_trace_in_three_requests_is_three_imports_and_a_retry_adds_none(
    post: Post, base: Path
) -> None:
    parts = [
        _span(ROOT, "m1"), _span(CHILD, "m2", parent=ROOT), _span("0c" * 8, "m3", parent=ROOT),
    ]
    first = [post(part) for part in parts]
    names = [answer["capsule_id"] for answer in first]

    assert [_models(base / name) for name in names] == [["m1"], ["m2"], ["m3"]]
    # Nothing in the first request says that more of the trace follows.
    assert [answer["capsules"][0]["status_reasons"] for answer in first] == [
        [], ["parent_span_missing"], ["parent_span_missing"],
    ]
    # An exporter that repeats them in another order gets the capsule of each one back.
    again = {number: post(parts[number]) for number in (2, 0, 1)}
    assert [again[n]["capsule_id"] for n in range(3)] == names
    assert {answer["received_again"] for answer in again.values()} == {1}
    assert sorted(p.parent.name for p in base.glob("*/capsule.yaml")) == sorted(names)


def test_the_same_trace_id_from_another_credential_joins_nothing(post: Post, base: Path) -> None:
    token_store.issue("other", OTHER_TOKEN, "operate")
    mine = post(_span(ROOT, "m1"))
    before = _files(base / mine["capsule_id"])

    theirs = post(_span(CHILD, "m2", parent=ROOT), token=OTHER_TOKEN)

    assert _files(base / mine["capsule_id"]) == before
    # The parent is in the store, sent by somebody else: it stays missing, and is not named.
    assert theirs["capsules"][0]["status_reasons"] == ["parent_span_missing"]
    assert mine["capsule_id"] not in json.dumps(theirs)
    stored = b"".join(_files(base / theirs["capsule_id"]).values())
    assert mine["capsule_id"].encode() not in stored


def test_a_retry_that_succeeds_does_not_settle_the_attempt_before_it(
    post: Post, base: Path
) -> None:
    """The first attempt may have done its work and lost only the answer."""

    def tool(span_id: str) -> dict[str, Any]:
        return {**_span(span_id), "attributes": [
            _attribute("gen_ai.operation.name", "execute_tool"),
            _attribute("gen_ai.tool.name", "transfer"), _attribute("gen_ai.tool.call.id", "c1"),
        ]}

    unfinished = tool(ROOT)
    del unfinished["endTimeUnixNano"]
    lost = base / post(unfinished)["capsule_id"]
    before = _files(lost)
    done = base / post(tool(CHILD))["capsule_id"]

    assert _files(lost) == before
    [unknown], [known] = _records(lost, "tool-calls.jsonl"), _records(done, "tool-calls.jsonl")
    assert (unknown["status"], unknown["error"]["type"]) == ("error", "OTLPOutcomeUnknown")
    assert known["status"] == "success"
    assert (_manifest(lost)["status"], _manifest(done)["status"]) == ("partial", "success")


# ── links and names the sender made up ───────────────────────────────────────


def _link(trace: str, span_id: str) -> dict[str, Any]:
    return {
        "traceId": trace, "spanId": span_id,
        "attributes": [_attribute("link.note", "CANARY-LINK")],
    }


@pytest.mark.parametrize("level", ["standard", "forensic"])
@pytest.mark.parametrize("target", [(TRACE, ROOT), (FOREIGN, ROOT), (FOREIGN, CHILD)])
def test_a_span_link_is_not_followed_and_not_kept(
    target: tuple[str, str], level: str, post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first two name a span that another capsule was made from; the last names nothing."""
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    named = base / post(_span(ROOT, "m1", trace=target[0]))["capsule_id"]
    before = _files(named)
    plain = post(_span(CHILD, "m2"))
    linked = post(_span(CHILD, "m2", links=[_link(*target)]))

    assert _files(named) == before
    assert len({named.name, plain["capsule_id"], linked["capsule_id"]}) == 3
    [one], [other] = plain["capsules"], linked["capsules"]
    assert {**one, "capsule_id": ""} == {**other, "capsule_id": ""}  # nor does it change a status
    stored = b"".join(_files(base / linked["capsule_id"]).values())
    for text in (named.name, target[0], "CANARY-LINK"):
        assert text.encode() not in stored


def test_a_link_does_not_join_two_traces_that_are_split(
    post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SPLIT, "1")
    answer = post(
        _span(ROOT, "m1"), _span(CHILD, "m2", trace=FOREIGN, links=[_link(TRACE, ROOT)])
    )
    assert [_models(base / c["capsule_id"]) for c in answer["capsules"]] == [["m1"], ["m2"]]


@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_an_attribute_that_names_a_capsule_does_not_reach_it(
    level: str, post: Post, base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    victim = base / post(_span(ROOT, "m1"))["capsule_id"]
    before = _files(victim)
    claims = [
        _attribute(f"novafabric.{key}", victim.name)
        for key in ("run_id", "capsule_id", "parent_run_id", "parent_capsule_id")
    ]
    span = _span(CHILD, "m2")
    answer = post({**span, "attributes": span["attributes"] + claims}, resource=claims)

    forged = base / answer["capsule_id"]
    assert forged != victim
    assert _files(victim) == before
    manifest = _manifest(forged)
    assert manifest["run_id"] == forged.name
    assert victim.name not in json.dumps(manifest, default=str)
    # With content on, the claim is kept as what it is: an attribute nothing has checked.
    [record] = _records(forged)
    kept = record.pop("otlp.unmapped", {})
    assert victim.name not in json.dumps(record)
    assert (kept.get("novafabric.run_id") == victim.name) is (level == "forensic")
