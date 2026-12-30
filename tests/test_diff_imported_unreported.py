"""``nova diff`` does not read a field an imported record leaves out as a value.

An imported record holds only what its source reported (ADR-0428). Two records with no
reply compared as two empty replies, so ``--assert-no-regressions`` passed on runs
nothing was known about.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.diff._engine import DiffEngine
from novafabric.diff._report import DiffReport
from novafabric.diff._withheld import NOT_REPORTED

MESSAGES, CHOICES = "gen_ai.request.messages", "gen_ai.response.choices"
MODEL, SYSTEM = "gen_ai.request.model", "gen_ai.system"


def _call(*without: str, **over: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "model_call_id": "m1", "parent_span_id": "s1", "status": "success",
        "novafabric.mapping_version": "1", SYSTEM: "openai", MODEL: "m",
        MESSAGES: [{"role": "user", "content": "hi"}], CHOICES: [],
    }
    record.update(over)
    return {k: v for k, v in record.items() if k not in without}


def _withheld(*names: str) -> dict[str, Any]:
    return {name: {"digest": {"key_id": "k", "digest": name}} for name in names}


def _compare(tmp_path: Path, a: dict[str, Any], b: dict[str, Any]) -> DiffReport:
    capsules = []
    for name, record in (("a", a), ("b", b)):
        cap = tmp_path / name
        cap.mkdir()
        (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
        (cap / "model-calls.jsonl").write_text(json.dumps(record) + "\n")
        capsules.append(cap)
    return DiffEngine().compare(*capsules)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (_call(CHOICES), _call(CHOICES)),
        (_call(CHOICES), _call()),
        (_call(CHOICES), _call(**{CHOICES: [{"message": {"content": "yo"}}]})),
        (_call(MESSAGES), _call(MESSAGES)),
        (_call(MODEL), _call(MODEL)),
        (_call(MODEL), _call()),
        (_call(SYSTEM), _call()),
        # only the request was in the source: nothing says what was answered
        (
            _call(MESSAGES, CHOICES, **{"otlp.content_withheld": _withheld("gen_ai.input.messages")}),
            _call(MESSAGES, CHOICES, **{"otlp.content_withheld": _withheld("gen_ai.input.messages")}),
        ),
    ],
    ids=[
        "no-reply-either-side", "no-reply-against-empty", "no-reply-against-a-reply",
        "no-messages", "no-model", "model-on-one-side", "provider-on-one-side",
        "only-the-request-withheld",
    ],
)
def test_an_unreported_field_is_neither_equal_nor_changed(
    tmp_path: Path, a: dict[str, Any], b: dict[str, Any]
) -> None:
    report = _compare(tmp_path, a, b)

    (pair,) = report.model_call_pairs
    assert pair["content_not_comparable"] == NOT_REPORTED
    assert not pair["changed"] and not pair["provider_changed"]
    assert not report.is_complete


@pytest.mark.parametrize(
    "record",
    [
        _call(),
        _call(
            MESSAGES, CHOICES,
            **{"otlp.content_withheld": _withheld(
                "gen_ai.input.messages", "gen_ai.output.messages"
            )},
        ),
        _call(CHOICES, status="error", error={"type": "Timeout", "message": "boom"}),
        _call(CHOICES, **{"gen_ai.operation.name": "embeddings"}),
    ],
    ids=["everything-reported", "content-withheld", "a-failed-call", "embeddings"],
)
def test_a_record_that_reports_all_it_has_still_compares(
    tmp_path: Path, record: dict[str, Any]
) -> None:
    report = _compare(tmp_path, record, record)

    assert report.is_complete and not report.has_changes
    assert report.content_not_comparable_count == 0


def test_a_change_in_a_reported_field_is_still_a_change(tmp_path: Path) -> None:
    report = _compare(tmp_path, _call(CHOICES), _call(CHOICES, **{MODEL: "other"}))

    (pair,) = report.model_call_pairs
    assert pair["changed"] and pair["request_changed"] and not pair["response_changed"]
    assert report.has_changes
