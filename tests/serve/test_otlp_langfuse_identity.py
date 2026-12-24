"""What a Langfuse trace id joins when its spans reach a server that seals: nothing.

The spans are the ones the Langfuse Python SDK 5.3.0 wrote, under a made-up trace id.
Unsealed capsules, both encodings and other credentials: ``test_otlp_trace_identity.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

pytest.importorskip("fastapi")
pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")

from fastapi.testclient import TestClient  # noqa: E402
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (  # noqa: E402
    ExportTraceServiceRequest,
)

from novafabric.cli.main import app as cli_app  # noqa: E402
from novafabric.interop.otlp_export import build_trace_request  # noqa: E402
from novafabric.otel.genai_emitter import run_span_ids  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from serve.test_otlp_split_traces import seal_profile  # noqa: E402, F401
from serve.test_otlp_trace_identity import TOKEN, _files, _manifest, _models, base  # noqa: E402, F401

SDK = Path(__file__).parents[1] / "fixtures" / "otlp" / "langfuse-sdk-5.3.0" / "run.pb"
TRACE, SECOND = bytes.fromhex("5e" * 16), bytes.fromhex("6f" * 16)
#: The SDK's span numbers. 4 is the root, which only groups; the others are its children.
LINKED, WRAPPED, TOOL, ROOT, THIRD_PARTY = 1, 2, 3, 4, 5
Post = Callable[..., Any]


@pytest.fixture
def post(base: Path, tmp_path: Path, seal_profile: Path) -> Post:  # noqa: F811
    client = TestClient(create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db"))

    def send(*requests: ExportTraceServiceRequest) -> Any:
        whole = ExportTraceServiceRequest()
        for request in requests:
            whole.MergeFrom(request)
        response = client.post(
            "/api/otlp/v1/traces",
            content=whole.SerializeToString(),
            headers={
                "Host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/x-protobuf",
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    return send


def _sdk(*numbers: int, trace: bytes = TRACE, session: str = "") -> ExportTraceServiceRequest:
    """The SDK's export with only the spans *numbers*."""
    request = ExportTraceServiceRequest.FromString(SDK.read_bytes())
    for resource in request.resource_spans:
        for scope in resource.scope_spans:
            kept = [s for s in scope.spans if int.from_bytes(s.span_id, "big") in numbers]
            for span in kept:
                span.trace_id = trace
                if session:
                    span.attributes.add(key="session.id").value.string_value = session
            del scope.spans[:]
            scope.spans.extend(kept)
    return request


def _other_source(number: int) -> ExportTraceServiceRequest:
    """One call of a program that is not Langfuse and states the same trace id."""
    request = ExportTraceServiceRequest()
    scope = request.resource_spans.add().scope_spans.add()
    scope.scope.name, scope.scope.version = "another-sender", "1.0"
    span = scope.spans.add(
        name="chat", trace_id=TRACE, span_id=number.to_bytes(8, "big"),
        start_time_unix_nano=1_700_000_000 * 10**9, end_time_unix_nano=1_700_000_001 * 10**9,
    )
    for key, value in (("gen_ai.operation.name", "chat"), ("gen_ai.request.model", "other")):
        span.attributes.add(key=key).value.string_value = value
    return request


def _verifies(capsule: Path, seal_config: Path) -> bool:
    argv = ["verify", str(capsule), "--seal-config", str(seal_config)]
    return CliRunner().invoke(cli_app, argv).exit_code == 0


def test_later_batches_and_a_second_source_leave_the_sealed_capsules_unchanged(
    post: Post, base: Path, seal_profile: Path  # noqa: F811
) -> None:
    """An OpenTelemetry exporter sends a span when it ends, so the root comes last."""
    sealed: dict[Path, dict[str, bytes]] = {}
    reasons = []
    for request in (
        _sdk(LINKED), _sdk(WRAPPED, TOOL), _sdk(ROOT, THIRD_PARTY), _other_source(9),
    ):
        answer = post(request)
        assert answer["sealed"] is True
        reasons.append(answer["capsules"][0]["status_reasons"])
        for capsule, before in sealed.items():
            assert _files(capsule) == before
        capsule = base / answer["capsule_id"]
        assert capsule not in sealed
        sealed[capsule] = _files(capsule)

    # The root's arrival settles nothing for the batches that came before it.
    assert reasons == [["parent_span_missing"], ["parent_span_missing"], [], []]
    assert [_models(capsule) for capsule in sealed] == [["synthetic-model"]] * 3 + [["other"]]
    assert all(_verifies(capsule, seal_profile) for capsule in sealed)


def test_a_last_batch_with_only_the_root_makes_no_capsule(post: Post, base: Path) -> None:  # noqa: F811
    post(_sdk(LINKED, WRAPPED, TOOL, THIRD_PARTY))
    answer = post(_sdk(ROOT))
    assert (answer["capsule_id"], answer["spans_skipped"]) == (None, 1)
    assert len(list(base.glob("*/capsule.yaml"))) == 1


@pytest.mark.parametrize("split", ["0", "1"])
@pytest.mark.parametrize(("number", "reasons"), [(9, []), (LINKED, ["duplicate_span_id"])])
def test_two_sources_of_one_trace_in_one_request_are_both_named(
    number: int, reasons: list[str], split: str, post: Post, base: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A collector can merge them. One trace id is one capsule, and no call is dropped."""
    monkeypatch.setenv("NOVA_OTLP_SPLIT_TRACES", split)
    answer = post(_sdk(LINKED, ROOT), _other_source(number))

    [entry] = answer["capsules"]
    assert entry["status_reasons"] == reasons
    capsule = base / entry["capsule_id"]
    assert _models(capsule) == ["synthetic-model", "other"]
    producers = str(_manifest(capsule)["metadata"])
    assert "langfuse-sdk@5.3.0" in producers and "another-sender@1.0" in producers


def test_two_runs_of_one_session_are_two_capsules(
    post: Post, base: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("NOVA_OTLP_SPLIT_TRACES", "1")
    answer = post(*(_sdk(LINKED, ROOT, trace=t, session="s-CANARY") for t in (TRACE, SECOND)))

    assert [entry["status_reasons"] for entry in answer["capsules"]] == [[], []]
    for entry in answer["capsules"]:
        # Nothing in either capsule says that the two belong together.
        assert b"s-CANARY" not in b"".join(_files(base / entry["capsule_id"]).values())


def test_an_imported_run_is_exported_under_ids_of_its_own(post: Post, base: Path) -> None:  # noqa: F811
    capsule = base / post(_sdk(LINKED, ROOT))["capsule_id"]
    before = _files(capsule)
    request = build_trace_request(capsule)

    assert build_trace_request(capsule) == request  # so a resend is not a second trace
    spans = request["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert {span["traceId"] for span in spans} == {run_span_ids(capsule.name)[0]}
    # The source's id is in neither, so an export cannot be matched to it by id.
    assert TRACE.hex() not in str(request)
    assert TRACE.hex().encode() not in b"".join(before.values())
    assert _files(capsule) == before
