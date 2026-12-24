"""An OpenLineage export never reports a run as COMPLETE without evidence that it was.

``build_events_from_capsule`` read a missing or unreadable ``exit_code`` as 0, so a
capsule without one (``exit_code`` is required only for ``cli-wrapper`` capsules;
any client can upload one to ``nova serve``) went out as ``COMPLETE`` even when its
``status`` said ``failure``. A ``capsule.yaml`` that is not a mapping raised
``AttributeError``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.lineage._openlineage import build_complete_event, build_events_from_capsule


def _capsule(path: Path, **fields: Any) -> Path:
    manifest: dict[str, Any] = {
        "run_id": "RUN1",
        "command": ["python", "train.py"],
        "created_at": "2026-05-08T12:00:00.000000Z",
        "finished_at": "2026-05-08T12:01:00.000000Z",
    }
    manifest.update(fields)
    manifest = {k: v for k, v in manifest.items() if v is not None}
    (path / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return path


def _terminal(path: Path) -> str:
    events = build_events_from_capsule(path)
    assert [e["eventType"] for e in events][:1] == ["START"]
    return str(events[1]["eventType"])


# ── an integer exit code decides, as before ───────────────────────────────


def test_exit_code_zero_is_complete(tmp_path: Path) -> None:
    assert _terminal(_capsule(tmp_path, exit_code=0, status="success")) == "COMPLETE"


def test_non_zero_exit_code_is_fail(tmp_path: Path) -> None:
    assert _terminal(_capsule(tmp_path, exit_code=2, status="failure")) == "FAIL"


def test_exit_code_as_a_digit_string_still_decides(tmp_path: Path) -> None:
    assert _terminal(_capsule(tmp_path, exit_code="1")) == "FAIL"
    assert _terminal(_capsule(tmp_path, exit_code="0")) == "COMPLETE"


def test_negative_exit_code_string_is_fail(tmp_path: Path) -> None:
    assert _terminal(_capsule(tmp_path, exit_code="-9")) == "FAIL"


@pytest.mark.parametrize("status", ["failure", "partial", "aborted"])
def test_exit_code_zero_does_not_hide_an_unsuccessful_status(tmp_path: Path, status: str) -> None:
    # An adapter run that is partial keeps exit_code 0.
    assert _terminal(_capsule(tmp_path, exit_code=0, status=status)) == "FAIL"


def test_capsule_without_a_command_is_still_exported(tmp_path: Path) -> None:
    # Imported capsules (OTLP, Temporal) record ``command: []``.
    _capsule(tmp_path, command=[], capture_mode="otel-import", status="partial")
    events = build_events_from_capsule(tmp_path)
    assert [e["eventType"] for e in events] == ["START", "FAIL"]
    assert events[0]["job"]["name"] == events[1]["job"]["name"] == "otel.import"


def test_capsule_without_a_run_id_has_no_events(tmp_path: Path) -> None:
    assert build_events_from_capsule(_capsule(tmp_path, run_id="", command=[])) == []


# ── no exit code: status decides ──────────────────────────────────────────


def test_failed_status_without_exit_code_is_fail_not_complete(tmp_path: Path) -> None:
    # Before: exit_code absent → 0 → COMPLETE, despite status: failure.
    assert _terminal(_capsule(tmp_path, status="failure")) == "FAIL"


@pytest.mark.parametrize("status", ["partial", "aborted"])
def test_interrupted_status_without_exit_code_is_fail(tmp_path: Path, status: str) -> None:
    assert _terminal(_capsule(tmp_path, status=status)) == "FAIL"


def test_success_status_without_exit_code_is_complete(tmp_path: Path) -> None:
    assert _terminal(_capsule(tmp_path, status="success")) == "COMPLETE"


def test_unreadable_exit_code_falls_back_to_status(tmp_path: Path) -> None:
    # Before: int("killed") raised, and the handler substituted 0 → COMPLETE.
    assert _terminal(_capsule(tmp_path, exit_code="killed", status="failure")) == "FAIL"


# ── neither: unknown, never COMPLETE ──────────────────────────────────────


def test_no_exit_code_and_no_status_is_other(tmp_path: Path) -> None:
    assert _terminal(_capsule(tmp_path)) == "OTHER"


def test_boolean_exit_code_is_not_an_exit_code(tmp_path: Path) -> None:
    assert _terminal(_capsule(tmp_path, exit_code=True)) == "OTHER"


def test_unknown_status_and_null_exit_code_is_other(tmp_path: Path) -> None:
    (tmp_path / "capsule.yaml").write_text(
        "run_id: RUN1\ncommand: [python, x.py]\nexit_code: null\nstatus: weird\n"
    )
    assert _terminal(tmp_path) == "OTHER"


# ── malformed manifest: no traceback ──────────────────────────────────────


@pytest.mark.parametrize("document", ["- a\n- b\n", "just a string\n", "42\n"])
def test_manifest_that_is_not_a_mapping_yields_no_events(tmp_path: Path, document: str) -> None:
    (tmp_path / "capsule.yaml").write_text(document)
    assert build_events_from_capsule(tmp_path) == []


# ── the capture-time call is unchanged ────────────────────────────────────


def test_build_complete_event_keeps_its_exit_code_rule(tmp_path: Path) -> None:
    ok = build_complete_event("R", ["python"], tmp_path, 0, "t1", "t0")
    bad = build_complete_event("R", ["python"], tmp_path, 3, "t1", "t0")
    assert (ok["eventType"], bad["eventType"]) == ("COMPLETE", "FAIL")


def test_build_complete_event_accepts_an_explicit_event_type(tmp_path: Path) -> None:
    event = build_complete_event("R", ["python"], tmp_path, 0, "t1", "t0", event_type="OTHER")
    assert event["eventType"] == "OTHER"
