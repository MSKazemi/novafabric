"""A transition is applied only to the state the caller read; history names who made it.

Two writers that both read ``open`` used to both succeed, and the second silently replaced
the first one's transition and history entry.
"""

from __future__ import annotations

import multiprocessing as mp
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from novafabric.compliance.incident.models import (
    Incident,
    IncidentSeverity,
    IncidentStaleError,
    IncidentStatus,
    IncidentTransitionError,
)
from novafabric.compliance.incident.store import IncidentStore

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _new(db: Path) -> str:
    with IncidentStore(db) as store:
        return store.create(
            Incident(
                title="t",
                classification="unauthorized_tool_use",
                severity=IncidentSeverity.HIGH,
                occurred_at=NOW,
            )
        ).id


def _transition_after_both_have_read(
    db: str, incident_id: str, target: str, barrier: Any, results: Any
) -> None:
    """One process: read, wait until the other has read too, then write."""
    step = Incident.transitioned

    def wait_then_step(self: Incident, *args: Any, **kwargs: Any) -> Incident:
        barrier.wait(timeout=60)  # the store has read; neither process has written
        return step(self, *args, **kwargs)

    Incident.transitioned = wait_then_step  # type: ignore[method-assign]  # this process only
    try:
        with IncidentStore(Path(db)) as store:
            store.transition(incident_id, IncidentStatus(target), actor=f"writer-{target}")
        results.put((target, "applied"))
    except Exception as exc:  # noqa: BLE001 -- reported to the parent by class name
        results.put((target, type(exc).__name__))


def test_of_two_concurrent_transitions_one_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "incidents.db"
    incident_id = _new(db)
    ctx = mp.get_context("spawn")
    barrier, results = ctx.Barrier(2), ctx.Queue()
    writers = [
        ctx.Process(
            target=_transition_after_both_have_read,
            args=(str(db), incident_id, target, barrier, results),
        )
        for target in ("reported", "closed")
    ]
    for writer in writers:
        writer.start()
    outcomes = dict(results.get(timeout=120) for _ in writers)
    for writer in writers:
        writer.join(timeout=60)

    assert sorted(outcomes.values()) == ["IncidentStaleError", "applied"], outcomes
    (winner,) = [target for target, outcome in outcomes.items() if outcome == "applied"]
    with IncidentStore(db) as store:
        stored = store.get(incident_id)
    assert stored.status.value == winner
    assert [(h.to_value, h.actor) for h in stored.history] == [(winner, f"writer-{winner}")]


def test_a_state_the_caller_no_longer_holds_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "incidents.db"
    incident_id = _new(db)
    with IncidentStore(db) as store:
        store.transition(incident_id, IncidentStatus.REPORTED, actor="first")
        with pytest.raises(IncidentStaleError, match="is reported, not open"):
            store.transition(
                incident_id, IncidentStatus.CLOSED, expected=IncidentStatus.OPEN, actor="second"
            )
        assert store.get(incident_id).status is IncidentStatus.REPORTED
    assert issubclass(IncidentStaleError, IncidentTransitionError)


def test_an_attestation_does_not_overwrite_a_transition_made_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "incidents.db"
    incident_id = _new(db)
    attach = Incident.with_attestation

    def someone_else_closes_first(self: Incident, *args: Any, **kwargs: Any) -> Incident:
        with IncidentStore(db) as other:
            other.transition(self.id, IncidentStatus.CLOSED, actor="other")
        return attach(self, *args, **kwargs)

    with IncidentStore(db) as store:
        monkeypatch.setattr(Incident, "with_attestation", someone_else_closes_first)
        with pytest.raises(IncidentStaleError):
            store.attach_attestation(incident_id, "att-1")
        stored = store.get(incident_id)
    assert (stored.status, stored.attestation_ref) == (IncidentStatus.CLOSED, None)


def test_a_record_written_without_an_actor_still_reads(tmp_path: Path) -> None:
    db = tmp_path / "incidents.db"
    incident_id = _new(db)
    with IncidentStore(db) as store:
        store.transition(incident_id, IncidentStatus.REPORTED)
        assert store.get(incident_id).history[0].actor is None
