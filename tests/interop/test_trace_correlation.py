"""Which capsules and deliveries share a trace id: listed, never joined, no content."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.interop import otlp_delivery, trace_correlation
from novafabric.interop.otlp_export import _Reply
from novafabric.interop.trace_correlation import TraceCorrelationError, correlate
from novafabric.otel.genai_emitter import run_span_ids

PROMPT = "PROMPT-TEXT-MUST-STAY-LOCAL"
TRACE_A = "0af7651916cd43dd8448eb211c80319c"
TRACE_B = "4bf92f3577b34da6a3ce929d0e0e4736"


def _run_id(number: int) -> str:
    return f"01HZY000000000000000{number:06d}"


def _capsule(
    root: Path,
    number: int,
    *,
    name: str | None = None,
    metadata: dict[str, str] | None = None,
    mlflow: tuple[str, ...] = (),
) -> Path:
    directory = root / (name or _run_id(number))
    directory.mkdir()
    manifest: dict[str, Any] = {"run_id": _run_id(number), "status": "success"}
    if metadata is not None:
        manifest["metadata"] = metadata
    (directory / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    records = [
        {
            "gen_ai.request.messages": [{"role": "user", "content": PROMPT}],
            "extensions": {"io.novafabric.mlflow": {"trace_id": f"tr-{trace}"}},
        }
        for trace in mlflow
    ]
    (directory / "model-calls.jsonl").write_text(
        "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
    )
    return directory


def _codes(report: trace_correlation.CorrelationReport) -> list[str]:
    return [finding.code for finding in report.findings]


def test_one_trace_in_three_requests_is_listed_and_not_joined(tmp_path: Path) -> None:
    capsules = [
        _capsule(
            tmp_path,
            n,
            metadata={"otlp.trace_ids": TRACE_A, "otlp.request_digest": f"DIGEST{n}"},
        )
        for n in (1, 2, 3)
    ]
    report = correlate(capsules)
    assert _codes(report) == ["same_id_unknown_scope"]
    assert report.findings[0].trace_id == TRACE_A
    assert report.findings[0].capsules == tuple(_run_id(n) for n in (1, 2, 3))
    # Three capsules stay three capsules, each with its own export id.
    assert len({node.export_trace_id for node in report.capsules}) == 3
    assert report.read.capsules == 3


def test_two_traces_in_one_export_stay_two_identities(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, 1, metadata={"otlp.trace_ids": f"{TRACE_A},{TRACE_B}"})
    report = correlate([capsule])
    assert report.capsules[0].source_trace_ids == (TRACE_A, TRACE_B)
    assert report.findings == ()


def test_mlflow_ids_of_the_call_records_are_read(tmp_path: Path) -> None:
    capsules = [_capsule(tmp_path, 1, mlflow=(TRACE_A,)), _capsule(tmp_path, 2, mlflow=(TRACE_A,))]
    report = correlate(capsules)
    assert [node.source_trace_ids for node in report.capsules] == [(TRACE_A,), (TRACE_A,)]
    assert _codes(report) == ["same_id_unknown_scope"]


def test_the_same_request_stored_twice_and_one_received_again(tmp_path: Path) -> None:
    capsules = [
        _capsule(tmp_path, 1, metadata={"otlp.request_digest": "SAME"}),
        _capsule(tmp_path, 2, metadata={"otlp.request_digest": "SAME"}),
        _capsule(tmp_path, 3, metadata={"otlp.request_received_again": "2"}),
    ]
    report = correlate(capsules)
    assert _codes(report) == ["received_again", "repeated_request"]
    assert report.findings[1].capsules == (_run_id(1), _run_id(2))
    assert report.capsules[2].received_again == 2


def test_an_exported_run_sent_back_keeps_both_identities(tmp_path: Path) -> None:
    original = _capsule(tmp_path, 1)
    export_id = run_span_ids(_run_id(1))[0]
    again = _capsule(tmp_path, 2, metadata={"otlp.trace_ids": export_id})
    report = correlate([original, again])
    assert _codes(report) == ["source_id_is_export_id"]
    assert report.findings[0].capsules == (_run_id(1), _run_id(2))
    second = report.capsules[1]
    assert second.source_trace_ids == (export_id,)
    assert second.export_trace_id != export_id


def test_capsules_without_the_keys_are_never_joined(tmp_path: Path) -> None:
    report = correlate([_capsule(tmp_path, 1), _capsule(tmp_path, 2)])
    assert report.findings == ()
    assert {edge.basis for edge in report.edges} == {"derived"}


def test_trace_ids_are_bounded_and_other_text_is_ignored(tmp_path: Path) -> None:
    many = ",".join(f"{n:032x}" for n in range(1, 34))
    capsule = _capsule(
        tmp_path, 1, metadata={"otlp.trace_ids": f"{many},{'0' * 32},not-an-id,{PROMPT}"}
    )
    report = correlate([capsule])
    assert len(report.capsules[0].source_trace_ids) == 32
    assert report.capsules[0].source_trace_ids_unlisted == 1
    assert PROMPT not in report.model_dump_json()


def test_the_report_holds_no_content(tmp_path: Path) -> None:
    report = correlate([_capsule(tmp_path, 1, mlflow=(TRACE_A,))])
    assert PROMPT not in report.model_dump_json()


def test_unreadable_capsules_and_lines_are_counted(tmp_path: Path) -> None:
    good = _capsule(tmp_path, 1, mlflow=(TRACE_A,))
    with (good / "model-calls.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("cut off\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    bad_id = tmp_path / "bad"
    bad_id.mkdir()
    (bad_id / "capsule.yaml").write_text("run_id: 'a b'\n", encoding="utf-8")
    report = correlate([good, empty, bad_id, tmp_path / "missing"])
    assert (report.read.capsules, report.read.unreadable) == (1, 3)
    assert report.read.records_skipped == 1


def test_a_path_the_system_cannot_look_at_ends_no_report(tmp_path: Path) -> None:
    long_name = tmp_path / ("a" * 400)  # ``lstat`` fails with ENAMETOOLONG
    read = correlate([long_name], deliveries=[long_name]).read
    assert (read.capsules, read.deliveries_unreadable) == (0, 1)


def test_a_linked_stream_makes_the_capsule_unreadable(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, 1)
    outside = tmp_path / "outside.jsonl"
    outside.write_text("{}\n", encoding="utf-8")
    (capsule / "model-calls.jsonl").unlink()
    (capsule / "model-calls.jsonl").symlink_to(outside)
    assert correlate([capsule]).read.unreadable == 1


def test_a_line_over_the_limit_is_skipped_and_the_next_one_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trace_correlation, "_MAX_LINE_BYTES", 256)
    capsule = _capsule(tmp_path, 1)
    record = {"extensions": {"io.novafabric.mlflow": {"trace_id": f"tr-{TRACE_B}"}}}
    (capsule / "model-calls.jsonl").write_text(
        "x" * 2000 + "\n" + json.dumps(record) + "\n", encoding="utf-8"
    )
    report = correlate([capsule])
    assert report.read.records_skipped == 1
    assert report.capsules[0].source_trace_ids == (TRACE_B,)


def test_one_folder_given_twice_is_one_capsule(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, 1, metadata={"otlp.trace_ids": TRACE_A})
    report = correlate([capsule, capsule.parent / "." / capsule.name, str(capsule)])
    assert report.read.capsules == 1
    assert report.findings == ()


def test_a_named_link_and_too_many_capsules_are_refused(tmp_path: Path) -> None:
    capsules = [_capsule(tmp_path, 1), _capsule(tmp_path, 2)]
    link = tmp_path / "link"
    link.symlink_to(capsules[0])
    with pytest.raises(TraceCorrelationError, match="symbolic link"):
        correlate([link])
    with pytest.raises(TraceCorrelationError, match="more than 1 capsule"):
        correlate(capsules, max_capsules=1)
    with pytest.raises(TraceCorrelationError, match="max_capsules"):
        correlate([], max_capsules=0)


def _deliver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replies: list[_Reply]
) -> tuple[Path, Path]:
    """A real receipt, written by the real sender with its network call replaced."""
    capsule = _capsule(tmp_path, 1)
    remaining = list(replies)
    monkeypatch.setattr(otlp_delivery, "_post", lambda *_a, **_k: remaining.pop(0))
    monkeypatch.setattr(otlp_delivery, "_sleep", lambda _seconds: None)
    result = otlp_delivery.deliver_capsule(
        capsule,
        "http://127.0.0.1:4318/v1/traces",
        allowed_hosts=("127.0.0.1",),
        receipt_dir=tmp_path / "receipts",
        max_attempts=len(replies),
    )
    assert result.receipt_path is not None
    return capsule, result.receipt_path


def test_a_delivery_with_no_answer_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, receipt = _deliver(tmp_path, monkeypatch, [_Reply("unconfirmed", None)])
    report = correlate([capsule], deliveries=[receipt])
    assert _codes(report) == ["delivery_unknown"]
    assert report.findings[0].trace_id == report.capsules[0].export_trace_id
    assert report.read.deliveries == 1
    assert "127.0.0.1" not in report.model_dump_json()
    assert "sender_observed" in {edge.basis for edge in report.edges}


def test_a_resend_after_no_answer_may_be_duplicated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies = [_Reply("unconfirmed", None), _Reply("accepted", 200)]
    capsule, receipt = _deliver(tmp_path, monkeypatch, replies)
    assert _codes(correlate([capsule], deliveries=[receipt])) == ["possibly_duplicated"]


@pytest.mark.parametrize(
    "last",
    [_Reply("rejected", 400), _Reply("unreachable", None), _Reply("retryable", 503)],
    ids=lambda reply: reply.status,
)
def test_a_failed_resend_after_no_answer_stays_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, last: _Reply
) -> None:
    replies = [_Reply("unconfirmed", None), last]
    capsule, receipt = _deliver(tmp_path, monkeypatch, replies)
    assert _codes(correlate([capsule], deliveries=[receipt])) == ["delivery_unknown"]


def test_a_plain_refusal_is_not_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    capsule, receipt = _deliver(tmp_path, monkeypatch, [_Reply("rejected", 400)])
    assert correlate([capsule], deliveries=[receipt]).findings == ()


def test_a_path_that_cannot_be_searched_is_counted(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        report = correlate([locked / "capsule"], deliveries=[locked / "receipt.json"])
    finally:
        locked.chmod(0o700)
    # The seal check may count the capsule first: it cannot verify what it cannot open.
    assert report.read.unreadable + report.read.seal_broken == 1
    assert (report.read.capsules, report.read.deliveries_unreadable) == (0, 1)


def test_a_damaged_or_foreign_receipt_is_counted(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"receipt_version": 2}), encoding="utf-8")
    report = correlate([], deliveries=[broken, other, tmp_path / "missing.json"])
    assert (report.read.deliveries, report.read.deliveries_unreadable) == (0, 3)
    assert report.findings == ()
