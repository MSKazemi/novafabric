"""examples/typescript-ai-sdk: the qualification script, without Node.

The agent is replaced by one that posts the exports recorded from the same agent
(tests/fixtures/otlp/vercel-ai-sdk-7.1.18), so everything after the agent is the real
CLI, the real ingest route and the real offline checks. Installing the packages and
running ``agent.mts`` need Node and the npm registry and are not covered here.
"""

from __future__ import annotations

import importlib.util
import json
import re
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "typescript-ai-sdk"
FIXTURES = ROOT / "tests" / "fixtures" / "otlp" / "vercel-ai-sdk-7.1.18"
SCENARIOS = ("tool-turn", "tool-error", "cut-stream")


@pytest.fixture(scope="module")
def example() -> ModuleType:
    spec = importlib.util.spec_from_file_location("typescript_ai_sdk_run", EXAMPLE / "run.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _recorded_agent(mode: str, env: dict[str, str]) -> dict[str, Any]:
    """Sends the recorded exports, as the TypeScript agent's exporter does."""
    for name in SCENARIOS if mode == "on" else ():
        request = urllib.request.Request(
            env["NOVA_OTLP_URL"],
            data=(FIXTURES / f"{name}.json").read_bytes(),
            headers={
                "Authorization": f"Bearer {env['NOVA_OTLP_TOKEN']}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            assert response.status == 200
    return _ledger(mode)


def _ledger(mode: str) -> dict[str, Any]:
    """What the fixture's generator counted, in the form ``agent.mts`` prints."""
    counted = json.loads((FIXTURES / "ledger.json").read_text())["scenarios"]
    return {
        "telemetry": mode,
        "refused_connections": [],
        "scenarios": [
            {k: counted[n][k] for k in ("model_requests", "tool_bodies_run")} | {"name": n}
            for n in SCENARIOS
        ],
    }


@pytest.fixture()
def capsules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The recorded exports as capsules, in scenario order."""
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    return [_ingest((FIXTURES / f"{n}.json").read_bytes(), tmp_path / n) for n in SCENARIOS]


def _ingest(export: bytes, directory: Path) -> Path:
    return write_ingest_capsule_finalized(ingest_otlp_json(json.loads(export)), directory)[0]


def test_the_recorded_agent_passes_every_step(example: ModuleType, tmp_path: Path) -> None:
    out, work = tmp_path / "out", tmp_path / "work"
    out.mkdir()
    work.mkdir()
    report: dict[str, Any] = {"steps_passed": []}
    example.qualify(out, work, _recorded_agent, report)

    assert len(report["steps_passed"]) == 8
    assert set(report["capsules"]) == set(SCENARIOS)
    assert any("importing machine" in limit for limit in report["not_captured"])


def test_the_capsules_are_matched_to_the_scenarios(
    example: ModuleType, capsules: list[Path]
) -> None:
    assert list(example.check_capsules(capsules, list(SCENARIOS))) == list(SCENARIOS)


def test_a_lost_export_fails_the_run(example: ModuleType, capsules: list[Path]) -> None:
    with pytest.raises(example.StepFailedError, match="2 capsules for 3 runs"):
        example.check_capsules(capsules[:2], list(SCENARIOS))


def test_a_capsule_that_hides_the_failed_tool_fails_the_run(
    example: ModuleType, capsules: list[Path]
) -> None:
    turn, _, cut = capsules
    with pytest.raises(example.StepFailedError, match="tool-error: the capsule states"):
        example.check_capsules([turn, turn, cut], list(SCENARIOS))


def test_content_in_a_capsule_fails_the_check(
    example: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    capsule = _ingest((FIXTURES / "tool-turn.json").read_bytes(), tmp_path)
    monkeypatch.setattr(example, "_withheld", lambda calls: True)
    with pytest.raises(example.StepFailedError, match="holds .*CANARY-PROMPT"):
        example.check_capsule(capsule, "tool-turn")


def test_content_that_is_not_listed_as_withheld_fails_the_check(
    example: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without it, an agent that sent no content would pass as content withheld."""
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    capsule = _ingest((FIXTURES / "inputs-off.json").read_bytes(), tmp_path)
    with pytest.raises(example.StepFailedError, match="no withheld content is listed"):
        example.check_capsule(capsule, "tool-turn")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"telemetry": "off"}, "asked for telemetry on"),
        ({"refused_connections": ["203.0.113.9"]}, "leave loopback"),
        ({"scenarios": []}, "the agent ran"),
    ],
)
def test_an_agent_that_did_something_else_is_refused(
    example: ModuleType, change: dict[str, Any], message: str
) -> None:
    ledger = _ledger("on")
    example.check_ledger(ledger, "on")
    with pytest.raises(example.StepFailedError, match=message):
        example.check_ledger(ledger | change, "on")


def test_the_callers_secrets_are_not_passed_on(
    example: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("OPENAI_API_KEY", "NPM_TOKEN", "NOVA_CAPTURE_LEVEL", "OTEL_SERVICE_NAME"):
        monkeypatch.setenv(name, "set-by-the-caller")
    env = example._environment(tmp_path, *example._NPM_ENV)
    assert "set-by-the-caller" not in env.values()
    assert env["HOME"] == str(tmp_path)


def test_missing_or_old_node_is_not_a_pass(
    example: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(example.shutil, "which", lambda name: None)
    assert example.main([str(tmp_path / "a")]) == 77
    monkeypatch.setattr(example.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(example, "node_version", lambda node: (22, 5))
    assert example.main([str(tmp_path / "b")]) == 77
    assert "Node 22.6" in capsys.readouterr().err
    assert not (tmp_path / "a").exists() and not (tmp_path / "b").exists()


def test_a_failed_step_exits_1_and_is_named_in_the_report(
    example: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        raise example.StepFailedError("npm ci exited 1")

    monkeypatch.setattr(example.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(example, "node_version", lambda node: (24, 0))
    monkeypatch.setattr(example, "install_agent", broken)
    assert example.main([str(tmp_path / "out")]) == 1
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert (report["passed"], report["failed"]) == (False, "npm ci exited 1")


def test_every_package_is_pinned_and_comes_from_the_registry() -> None:
    package = json.loads((EXAMPLE / "package.json").read_text())
    lock = json.loads((EXAMPLE / "package-lock.json").read_text())["packages"]
    root = lock.pop("")
    assert root["dependencies"] == package["dependencies"]
    assert root["engines"] == package["engines"]
    for name, version in package["dependencies"].items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), name
        assert lock[f"node_modules/{name}"]["version"] == version
    for path, entry in lock.items():
        assert entry["resolved"].startswith("https://registry.npmjs.org/"), path
        assert entry["integrity"].startswith("sha512-"), path
        assert "hasInstallScript" not in entry, path
