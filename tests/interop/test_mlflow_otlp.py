"""MLflow OTLP export, tested against a local fake receiver only."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest
import yaml

from novafabric.interop.mlflow_otlp import export_to_mlflow
from novafabric.interop.otlp_delivery import deliver_capsule
from novafabric.interop.otlp_export import OtlpExportError

from .test_otlp_export import CONTENT, Receiver, _capsule, receiver

__all__ = ["receiver"]  # the imported fixture


def test_sends_metadata_to_the_named_experiment(tmp_path: Path, receiver: Receiver) -> None:
    result = export_to_mlflow(
        _capsule(tmp_path),
        receiver.url,
        experiment_id="7",
        headers={"Authorization": "Bearer fake"},
    )

    assert (result.status, result.spans_sent, result.rejected_spans) == ("accepted", 3, 0)
    ((_, headers, body),) = receiver.requests
    assert headers["x-mlflow-experiment-id"] == "7"
    assert headers["authorization"] == "Bearer fake"
    for text in CONTENT:
        assert text.encode() not in body


def test_partially_rejected_spans_are_reported(tmp_path: Path, receiver: Receiver) -> None:
    receiver.body = b'{"partialSuccess": {"rejectedSpans": "2"}}'

    result = export_to_mlflow(_capsule(tmp_path), receiver.url, experiment_id="7")

    assert (result.status, result.rejected_spans) == ("partial", 2)


@pytest.mark.parametrize(
    ("experiment_id", "headers"),
    [
        ("", None),
        ("7\r\nx-evil: 1", None),
        ("7", {"X-MLflow-Experiment-Id": "8"}),
    ],
)
def test_a_bad_experiment_id_sends_nothing(
    tmp_path: Path,
    receiver: Receiver,
    experiment_id: str,
    headers: dict[str, str] | None,
) -> None:
    with pytest.raises(OtlpExportError):
        export_to_mlflow(
            _capsule(tmp_path), receiver.url, experiment_id=experiment_id, headers=headers
        )

    assert receiver.requests == []


#: Built from two pieces so no scanner reads it as a real credential.
TOKEN = "ghp_" + "a1B2" * 9


@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_a_secret_planted_in_any_recorded_text_does_not_leave(
    tmp_path: Path, receiver: Receiver, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    capsule = _capsule(tmp_path, model=f"m {TOKEN}", tool=f"t {TOKEN}")
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    manifest |= {"agent_name": f"a {TOKEN}", "provider": f"p {TOKEN}", "command": [TOKEN]}
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    call = json.loads((capsule / "model-calls.jsonl").read_text(encoding="utf-8"))
    call |= {
        "gen_ai.system": f"s {TOKEN}",
        "gen_ai.operation.name": f"o {TOKEN}",
        "gen_ai.response.model": f"r {TOKEN}",
        "gen_ai.response.finish_reasons": [f"f {TOKEN}"],
        "gen_ai.request.messages": [{"role": "user", "content": TOKEN}],
        "parent_span_id": "s-1",
        "error": TOKEN,
        "status": "error",
    }
    (capsule / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    step = {"span_id": "s-1", "parent_span_id": "s-0", "name": f"n {TOKEN}", "status": TOKEN}
    (capsule / "trace.jsonl").write_text(json.dumps(step) + "\n", encoding="utf-8")

    result = export_to_mlflow(capsule, receiver.url, experiment_id="7")

    assert (result.status, result.spans_sent) == ("accepted", 4)
    ((path, headers, body),) = receiver.requests
    assert TOKEN not in f"{path} {headers} {body.decode()}"
    assert b"[REDACTED" in body, "names are sent redacted, so the absence above is not a drop"


@pytest.mark.parametrize(
    ("answer", "status"), [(400, "rejected"), (401, "rejected"), (404, "rejected"), (429, "retryable")]
)
def test_a_refusal_is_reported_with_its_code(
    tmp_path: Path, receiver: Receiver, answer: int, status: str
) -> None:
    receiver.status = answer

    result = export_to_mlflow(_capsule(tmp_path), receiver.url, experiment_id="7")

    assert (result.status, result.http_status) == (status, answer)
    assert len(receiver.requests) == 1


def test_a_server_that_never_answers_leaves_delivery_unknown(tmp_path: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/v1/traces"
        result = export_to_mlflow(_capsule(tmp_path), url, experiment_id="7", timeout_s=0.3)

    assert (result.status, result.http_status) == ("unconfirmed", None)


def test_a_time_that_is_not_one_is_left_out_not_invented(
    tmp_path: Path, receiver: Receiver
) -> None:
    capsule = _capsule(tmp_path)
    call = {"gen_ai.request.model": "m", "started_at": "yesterday", "finished_at": 17}
    (capsule / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")

    result = export_to_mlflow(capsule, receiver.url, experiment_id="7")

    # The model call and the tool call, which records no time: the receiver accepts both.
    assert (result.status, result.untimed_spans) == ("accepted", 2)
    ((_, _, body),) = receiver.requests
    _, chat, _ = json.loads(body)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert (len(chat["traceId"]), len(chat["spanId"])) == (32, 16)
    assert "startTimeUnixNano" not in chat and "endTimeUnixNano" not in chat


@pytest.mark.parametrize(
    "stamp",
    [
        "1969-12-31T23:59:59Z",  # before the epoch: a negative number of nanoseconds
        "9999-01-01T00:00:00Z",  # over the 64 bits OTLP gives a time
    ],
)
def test_a_time_otlp_cannot_carry_is_left_out_and_counted(
    tmp_path: Path, receiver: Receiver, stamp: str
) -> None:
    capsule = _capsule(tmp_path)
    call = {
        "gen_ai.request.model": "m",
        "started_at": "2026-07-04T00:00:00Z",
        "finished_at": stamp,
    }
    (capsule / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    (capsule / "tool-calls.jsonl").unlink()

    result = export_to_mlflow(capsule, receiver.url, experiment_id="7")

    assert result.untimed_spans == 1
    ((_, _, body),) = receiver.requests
    _, chat = json.loads(body)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert "startTimeUnixNano" in chat and "endTimeUnixNano" not in chat


def test_spans_that_all_have_both_times_count_as_none_untimed(
    tmp_path: Path, receiver: Receiver
) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "tool-calls.jsonl").unlink()

    assert export_to_mlflow(capsule, receiver.url, experiment_id="7").untimed_spans == 0


def test_the_delivery_queue_reports_untimed_spans(tmp_path: Path, receiver: Receiver) -> None:
    result = deliver_capsule(
        _capsule(tmp_path),
        receiver.url,
        allowed_hosts=["127.0.0.1"],
        receipt_dir=tmp_path / "receipts",
        headers={"x-mlflow-experiment-id": "7"},
    )

    assert (result.status, result.untimed_spans) == ("accepted", 1)
