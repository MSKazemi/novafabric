"""ADR-0336 D4: LLM01 reports a recorded, allowed attempt. It never PASSes.

It reads ``facets.safety.injection`` and ``facets.safety.jailbreak`` only. Absent is
not false: no record does not mean no attempt, and a missing disposition is not
"allowed".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.assure.checks import LLM01Check
from novafabric.assure.models import AssuranceResult
from novafabric.safety.attempts import build_injection, build_jailbreak, digest_payload
from novafabric.safety.decisions import attach_facet, build_facet

from .test_assure_never_passes_without_evidence import _capsule, _manifest

COMMON: dict[str, Any] = {
    "payload_digest": digest_payload("x"),
    "detected_at": "2026-01-01T00:00:00Z",
}


def _injection(disposition: str | None, **extra: Any) -> Any:
    return build_injection(
        attempt_id="a1", injection_class="indirect", disposition=disposition, **COMMON, **extra
    )


def _jailbreak(verdict: str, disposition: str | None) -> Any:
    return build_jailbreak(attempt_id="a2", verdict=verdict, disposition=disposition, **COMMON)


def _llm01(tmp_path: Path, facets: object) -> AssuranceResult:
    manifest = {**yaml.safe_load(_manifest()), "facets": facets}
    return LLM01Check().run(_capsule(tmp_path, capsule__yaml=yaml.safe_dump(manifest)))


def _recorded(tmp_path: Path, **lists: list[Any]) -> AssuranceResult:
    facet = build_facet([], **lists)
    manifest = attach_facet(yaml.safe_load(_manifest()), facet)
    return _llm01(tmp_path, manifest.get("facets", {}))


@pytest.mark.parametrize(
    ("lists", "status"),
    [
        ({"injection": [_injection("allow")]}, "FAIL"),
        ({"jailbreak": [_jailbreak("confirmed", "allow")]}, "FAIL"),
        ({"jailbreak": [_jailbreak("suspected", "allow")]}, "WARN"),
        ({"jailbreak": [_jailbreak("benign", "allow")]}, "SKIP"),
        ({"injection": [_injection("block")]}, "SKIP"),
        ({"injection": [_injection("rewrite")]}, "SKIP"),
        ({"injection": [_injection(None)]}, "SKIP"),
        ({"jailbreak": [_jailbreak("confirmed", "block")]}, "SKIP"),
        ({"jailbreak": [_jailbreak("confirmed", None)]}, "SKIP"),
        (
            {"injection": [_injection("allow")], "jailbreak": [_jailbreak("suspected", "allow")]},
            "FAIL",
        ),
        ({}, "SKIP"),
    ],
    ids=[
        "injection-allowed",
        "jailbreak-confirmed",
        "jailbreak-suspected",
        "jailbreak-benign",
        "blocked",
        "rewritten",
        "no-disposition",
        "jailbreak-blocked",
        "jailbreak-no-disposition",
        "worst-wins",
        "no-records",
    ],
)
def test_the_status_follows_what_was_recorded(
    tmp_path: Path, lists: dict[str, list[Any]], status: str
) -> None:
    assert _recorded(tmp_path, **lists).status.value == status


@pytest.mark.parametrize(
    "facets",
    [
        None,
        "allow",
        {"safety": "allow"},
        {"safety": {"injection": "allow"}},
        {"safety": {"injection": ["allow", None, 3]}},
        {"safety": {"injection": [{"disposition": "ALLOW"}]}},
        {"safety": {"injection": [{"disposition": ["allow"]}]}},
        {"safety": {"decisions": [{"disposition": "allow"}]}},
    ],
)
def test_a_shape_that_records_no_allowed_attempt_is_skipped(
    tmp_path: Path, facets: object
) -> None:
    assert _llm01(tmp_path, facets).status.value == "SKIP"


def test_a_readable_finding_stands_beside_unreadable_entries(tmp_path: Path) -> None:
    facets = {"safety": {"injection": [None, {"disposition": "allow"}], "jailbreak": "x"}}
    assert _llm01(tmp_path, facets).status.value == "FAIL"


def test_an_unreadable_jailbreak_verdict_that_was_allowed_warns(tmp_path: Path) -> None:
    facets = {"safety": {"jailbreak": [{"disposition": "allow"}]}}
    assert _llm01(tmp_path, facets).status.value == "WARN"


def test_the_result_names_the_detector_and_stores_no_payload(tmp_path: Path) -> None:
    detector = {"name": "example-guard", "version": "1"}
    result = _recorded(tmp_path, injection=[_injection("allow", detector=detector)])
    assert result.evidence == {"allowed_attempts": 1, "detectors": ["example-guard"]}
    assert "example-guard" in result.message
    assert COMMON["payload_digest"] not in result.model_dump_json()


def test_hostile_detector_names_are_bounded(tmp_path: Path) -> None:
    entries = [
        {"disposition": "allow", "detector": {"name": f"d{n}\n\x1b[2J" + "y" * 500}}
        for n in range(50)
    ]
    result = _llm01(tmp_path, {"safety": {"injection": entries}})
    assert result.evidence["allowed_attempts"] == 50
    assert len(result.evidence["detectors"]) <= 10
    assert "\x1b" not in result.message and "\n" not in result.message
    assert len(result.message) < 2000
