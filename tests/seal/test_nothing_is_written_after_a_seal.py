"""Guard: what the product seals, it does not write again.

Every flow that makes a capsule runs here with sealing on. The capsule is read at
the moment its seal is written and again when the flow has returned: the two must
hold the same files with the same bytes. A new write after the seal fails here.

The one known exception is listed with its files: ``nova eval experiment`` scores
a finished capsule, so it can only add its facet and scores afterwards. The seal
reports them as not covered; it never covers less than it did.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _sealed_capsule import nothing_added
from eval.test_tool_report import _garak, _write_jsonl

from novafabric.capture import finalize
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.eval.experiment import ExperimentTarget, TargetKind
from novafabric.eval.experiment_dataset import load_dataset
from novafabric.eval.experiment_runner import run_experiment
from novafabric.eval.score_store import capsule_scores
from novafabric.eval.tool_report import parse_garak, write_test_run_capsule
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._flags import ReplayFlags
from novafabric.sdk.agent import agent

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

_Files = dict[str, str]


def _files(capsule: Path) -> _Files:
    return {
        p.relative_to(capsule).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(capsule.rglob("*"))
        if p.is_file() and p.relative_to(capsule).parts[0] != ".seal"
    }


@pytest.fixture
def at_seal(monkeypatch: pytest.MonkeyPatch) -> dict[Path, _Files]:
    """Each sealed capsule's files as they were when its seal was written."""
    seen: dict[Path, _Files] = {}
    write = finalize._write_seal_files

    def _record(capsule_dir: Path, bundle: Any) -> None:
        write(capsule_dir, bundle)
        seen[capsule_dir] = _files(capsule_dir)

    monkeypatch.setattr(finalize, "_write_seal_files", _record)
    return seen


def _capture(tmp_path: Path) -> None:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    orch.run(command=[sys.executable, "-c", "print('hi')"])


def _mocked_replay(tmp_path: Path) -> None:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    capsule = orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir
    flags = ReplayFlags(mode="mocked", output_dir=tmp_path / "replays")
    ReplayEngine(capsule_dir=capsule, flags=flags, base_dir=tmp_path / "replays").run()


def _intervention_replay(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "capsule.yaml").write_text("run_id: source\n")
    (source / "tool-calls.jsonl").write_text(
        json.dumps({"tool_call_id": "t1", "tool_name": "db", "result": {"rows": 3}}) + "\n"
    )
    spec = tmp_path / "spec.yaml"
    spec.write_text(
        "target: {stream: tool-calls, event_index: 0}\nreplace_tool_result: {rows: 0}\n"
    )
    flags = ReplayFlags(mode="intervention", intervention_file=spec)
    ReplayEngine(capsule_dir=source, flags=flags, base_dir=tmp_path / "replays").run()


def _decorated_agent(tmp_path: Path) -> None:
    @agent(name="guard", version="1.0", capsule_dir=tmp_path / "runs")
    def _run() -> str:
        return "done"

    _run()


def _test_report_import(tmp_path: Path) -> None:
    report = parse_garak(_write_jsonl(tmp_path, _garak()))
    write_test_run_capsule(report, tmp_path / "runs")


def _otel_import(tmp_path: Path) -> None:
    span = {
        "traceId": "0" * 31 + "1",
        "spanId": "0" * 15 + "1",
        "name": "chat demo",
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
            {"key": "gen_ai.request.model", "value": {"stringValue": "demo"}},
        ],
    }
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    write_ingest_capsule(ingest_otlp_json(payload), tmp_path / "runs")


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize(
    ("flow", "capsules"),
    [
        (_capture, 1),
        (_mocked_replay, 2),
        (_intervention_replay, 1),
        (_decorated_agent, 1),
        (_test_report_import, 1),
        (_otel_import, 1),
    ],
)
def test_a_sealed_capsule_is_not_written_again(
    tmp_path: Path,
    at_seal: dict[Path, _Files],
    flow: Callable[[Path], None],
    capsules: int,
) -> None:
    flow(tmp_path)

    assert len(at_seal) == capsules, "the flow did not seal what it was expected to"
    for capsule, sealed_files in at_seal.items():
        assert _files(capsule) == sealed_files, capsule


@pytest.mark.usefixtures("sealing")
def test_an_experiment_only_adds_its_scores(
    tmp_path: Path, at_seal: dict[Path, _Files]
) -> None:
    dataset = tmp_path / "items.jsonl"
    dataset.write_text(json.dumps({"item_id": "a", "input": "x", "expected": "x"}) + "\n")
    run_experiment(
        load_dataset(dataset),
        [sys.executable, "-c", "print('{input}')"],
        target=ExperimentTarget(kind=TargetKind.AGENT, ref="stub@1.0.0"),
        runs_dir=tmp_path / "runs",
    )

    ((capsule, sealed_files),) = at_seal.items()
    now = _files(capsule)
    assert {name: now.get(name) for name in sealed_files} == sealed_files
    assert "extensions/dev.novafabric.dataset-provenance/items.json" in sealed_files
    assert sorted(set(now) - set(sealed_files)) == []  # the scores go to the score store
    assert nothing_added(capsule)  # `nova verify --strict` finds nothing uncovered
    assert capsule_scores(capsule)
