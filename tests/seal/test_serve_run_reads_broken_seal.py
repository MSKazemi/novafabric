"""Diagnosis, completeness, replayability and forensics say when a seal does not verify."""

# ruff: noqa: F811 — the imported fixtures are used as test parameters.

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from .test_replay_capsule_verifies_when_sealed import _isolated  # noqa: F401
from .test_serve_verdicts_broken_seal import (  # noqa: F401
    TAMPERS,
    answer,
    assert_flagged,
    capsule,
    client,
    edit_output,
    extra,
)


def _urls(run_id: str) -> list[str]:
    return [
        f"/api/runs/{run_id}/diagnose",
        f"/api/evidence/completeness/{run_id}",
        f"/api/runs/{run_id}/replayability",
        f"/api/runs/{run_id}/forensics-timeline",
    ]


@pytest.mark.parametrize("tamper", TAMPERS)
def test_every_read_is_flagged(client: TestClient, capsule: Path, tamper: Any) -> None:
    tamper(capsule)

    for url in _urls(capsule.name):
        assert_flagged(answer(client, "GET", url))


def test_a_sound_capsule_is_read_without_a_flag(client: TestClient, capsule: Path) -> None:
    for url in _urls(capsule.name):
        body = answer(client, "GET", url)
        assert "seal_status" not in body and "seal_reason" not in body, url
    replayability = answer(client, "GET", f"/api/runs/{capsule.name}/replayability")
    assert replayability["current"]["replayable"] != "none"


def test_the_diagnosis_note_says_so(client: TestClient, capsule: Path) -> None:
    edit_output(capsule)

    body = answer(client, "GET", f"/api/runs/{capsule.name}/diagnose")

    assert body["attribution"]["note"].startswith("The capsule's seal does not verify")


def test_replayability_does_not_read_as_replayable(client: TestClient, capsule: Path) -> None:
    edit_output(capsule)

    body = answer(client, "GET", f"/api/runs/{capsule.name}/replayability")

    assert body["current"]["replayable"] == "none"
    assert body["current"]["strict_mocked"] == "refuse"
    assert body["current"]["refusal"]
    assert body["recorded"] is None
    assert body["recorded_state"] != "present"
