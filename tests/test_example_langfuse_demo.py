"""examples/langfuse-demo: the offline path, with stand-ins on loopback.

Runs the real ``nova`` CLI. No Langfuse, key or network is used, so a pass here says
nothing about a real Langfuse; ``integrations/langfuse/live`` checks that.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent
EXAMPLE = REPO / "examples" / "langfuse-demo"


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def demo() -> ModuleType:
    return _load("langfuse_demo_run", EXAMPLE / "run.py")


def test_every_check_of_the_demo_passes(demo: ModuleType, tmp_path: Path) -> None:
    report: dict[str, Any] = demo.run(tmp_path / "out")
    assert report["checks"] == {name: "PASS" for name, _, _ in demo.CHECKS}
    assert report["langfuse"] == "stand-in"
    assert report["not_shown"]


def test_a_failed_check_is_printed_and_fails_the_demo(
    demo: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def wrong(_: Any) -> None:
        demo.expect(1, 2, "a number")

    monkeypatch.syspath_prepend(str(EXAMPLE))
    monkeypatch.setattr(demo, "CHECKS", [("bad", "is wrong", wrong), ("good", "is fine", str)])
    report = demo._flow(tmp_path)
    sys.modules.pop("stand_ins", None)
    assert report["checks"] == {"bad": "FAIL", "good": "PASS"}
    printed = capsys.readouterr().out
    assert "FAIL  bad: is wrong\n      AssertionError: a number: expected 2, got 1\n" in printed
    assert "1 of 2 checks passed. This does not show:" in printed

    monkeypatch.setattr(demo, "run", lambda out: report)
    assert demo.main([str(tmp_path / "new")]) == 1


def test_the_page_names_every_check_and_every_limit(demo: ModuleType) -> None:
    page = " ".join((EXAMPLE / "README.md").read_text(encoding="utf-8").split())
    assert [name for name, _, _ in demo.CHECKS if f"| `{name}` |" not in page] == []
    assert [limit for limit in demo.NOT_SHOWN if limit not in page] == []


def test_the_wheel_check_runs_every_command_of_the_readme() -> None:
    script = _load(
        "langfuse_demo_from_wheel",
        REPO / "integrations" / "langfuse" / "live" / "demo_from_wheel.py",
    )
    commands = script.readme_commands((EXAMPLE / "README.md").read_text(encoding="utf-8"))
    assert [code for _, code in commands] == [0, 0, 0, 0, 1]
    assert commands[2][0].endswith("examples/langfuse-demo/run.py ~/nova-langfuse-demo/out")


def test_the_made_up_span_has_the_fields_the_real_sdk_writes() -> None:
    """The recording is of Langfuse's SDK; the demo's file is hand-written after it."""
    trace_service = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    recorded = trace_service.ExportTraceServiceRequest.FromString(
        (REPO / "tests/fixtures/otlp/langfuse-sdk-5.3.0/run.pb").read_bytes()
    )
    real = {
        (item.key, item.value.WhichOneof("value"))
        for resource in recorded.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
        for item in span.attributes
    }
    made_up = json.loads((EXAMPLE / "langfuse-sdk-spans.json").read_text(encoding="utf-8"))
    (span,) = made_up["resourceSpans"][0]["scopeSpans"][0]["spans"]
    snake = {"stringValue": "string_value", "intValue": "int_value"}
    fields = {(item["key"], snake[kind]) for item in span["attributes"] for kind in item["value"]}
    assert fields <= real


def test_an_existing_output_directory_is_refused(
    demo: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert demo.main([str(tmp_path)]) == 2
    assert "exists already" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []
