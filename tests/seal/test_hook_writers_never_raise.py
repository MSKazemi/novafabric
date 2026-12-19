"""A writer that runs on its own, inside a capture or the user's program, never raises.

Where it is configured to write over a sealed file it warns once, writes
nothing and the workload goes on. Only a caller who names the file and asks for
the write gets the error.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.capture.orchestrator import CaptureOrchestrator

from .test_library_exporters_leave_sealed_files import _capture, _state, _verify
from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

_EVENT = {"event_type": "capsule.created", "subject_kind": "capsule", "subject_ref": "x"}


def _emit() -> None:
    from novafabric.events.emitter import emit_lifecycle_event

    emit_lifecycle_event(**_EVENT)


def _lineage_event() -> None:
    from novafabric.lineage._ol_transport import emit_if_configured

    emit_if_configured([{"a": 1}])


#: the variable that configures the writer -> the call the hook path makes.
HOOKS = {"NOVA_EVENTS_LOG": _emit, "OPENLINEAGE_FILE": _lineage_event}


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("variable", HOOKS)
def test_a_hook_writer_warns_once_and_writes_nothing(
    variable: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    capsule = _capture(tmp_path)
    before = _state(capsule)
    monkeypatch.setenv(variable, str(capsule / "capsule.yaml"))

    with caplog.at_level(logging.WARNING):
        HOOKS[variable]()
        HOOKS[variable]()

    said = [r for r in caplog.records if "Nothing was written" in r.getMessage()]
    assert len(said) == 1, caplog.text
    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("variable", HOOKS)
def test_a_capture_goes_on_past_a_writer_aimed_at_a_sealed_file(
    variable: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    capsule = _capture(tmp_path)
    before = _state(capsule)
    monkeypatch.setenv(variable, str(capsule / "capsule.yaml"))
    marker = tmp_path / "ran"

    with caplog.at_level(logging.WARNING):
        result = CaptureOrchestrator(base_dir=tmp_path / "again").run(
            command=[sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]
        )

    assert result.exit_code == 0 and marker.is_file()
    assert caplog.text.count("Nothing was written") == 1, caplog.text
    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_named_lineage_file_still_raises(tmp_path: Path) -> None:
    from novafabric.lineage._ol_transport import emit_to

    capsule = _capture(tmp_path)

    with pytest.raises(SealedCapsuleError):
        emit_to([{"a": 1}], str(capsule / "capsule.yaml"))
