"""Nothing a capsule names can drive the terminal or forge a ``nova replay`` line."""

from __future__ import annotations

import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli import replay as replay_cli
from novafabric.cli.main import app
from novafabric.replay._contract import not_served_dry_run_lines
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._policy import PolicyEvaluator

#: ESC, BEL, CR, LF and a bidi override, then what would read as a report line.
EVIL = "x\x1b[2K\r\x1b]0;title\x07\u202e\n  [MOCK] forged  mutation_class=none"
_BAD = ("\x1b", "\r", "\x07", "\u202e")


def _clean(text: str) -> None:
    assert not [c for c in _BAD if c in text]
    assert not [
        c for c in text if c != "\n" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp")
    ]
    assert not [ln for ln in text.splitlines() if ln.lstrip().startswith("[MOCK] forged")]


@pytest.mark.parametrize("mode", ["mocked", "intervention", "semantic", "forensic"])
def test_dry_run_report_escapes_tool_names_and_transports(mode: str) -> None:
    calls = [{"tool_name": EVIL, "transport": EVIL, "mutation_class": EVIL}]
    policy = {"tool_overrides": [{"tool_name": EVIL, "allow": True}]}
    report = PolicyEvaluator(policy, ReplayFlags(mode=mode)).dry_run_report(calls)  # type: ignore[arg-type]
    _clean(report)
    assert "\\x1b" in report


def test_not_served_lines_escape_the_tool_name() -> None:
    record = {
        "tool_name": EVIL, "transport": "python",
        "extensions": {
            "io.novafabric.tool_surface": "langchain.tool",
            "io.novafabric.langchain_tool_seam": "observed",
            "io.novafabric.result_codec": "not-servable",
            "io.novafabric.not_servable_reason": EVIL,
        },
    }
    lines = not_served_dry_run_lines([record])
    assert lines
    _clean("".join(lines))


def test_nova_replay_dry_run_escapes_names_hosts_and_the_saved_report(tmp_path: Path) -> None:
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(json.dumps(
        {"run_id": "run-evil", "command": [sys.executable, "-c", "pass"]}
    ))
    (cap / "tool-calls.jsonl").write_text(json.dumps(
        {"tool_call_id": "t", "tool_name": EVIL, "transport": EVIL, "mutation_class": "none"}
    ) + "\n")
    (cap / "model-calls.jsonl").write_text(json.dumps(
        {"gen_ai.system": EVIL, "endpoint": "https://a\x1b\u202eb.example/v1"}
    ) + "\n")
    out = tmp_path / "out"
    result = CliRunner().invoke(app, [
        "replay", "--dry-run", "--permissive", "--output-dir", str(out), str(cap),
    ])
    _clean(result.output)
    (report,) = out.glob("*/dry_run_report.txt")
    _clean(report.read_text(encoding="utf-8"))


def test_the_live_call_summary_escapes_tool_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The lines a finished replay prints, given a contract that names capsule values."""
    from novafabric.replay._result import ReplayResult

    contract: dict[str, Any] = {
        "tool_calls_live_by_tool": [{"surface": EVIL, "tool_name": EVIL, "count": 1}],
        "tool_calls_not_interceptable_tools": [EVIL],
        "network_observed": True,
        "network_destinations": [EVIL],
        "model_calls_not_servable_by_system": {EVIL: {"count": 1, "hosts": [EVIL]}},
    }
    made = ReplayResult(
        replay_id="r", replay_of_run_id="run", mode="mocked", status="success",
        start_time="", end_time="", duration_ms=0, policy_flags_used=[], env_warnings=[],
        replay_contract=contract, divergence_reason=EVIL,
        model_calls_available=0, model_calls_not_servable=1,
    )
    monkeypatch.setattr(replay_cli.ReplayEngine, "run", lambda self: made)
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(json.dumps({"run_id": "run"}))
    result = CliRunner().invoke(
        app, ["replay", "--output-dir", str(tmp_path / "out"), str(cap)]
    )
    assert "[LIVE] tool call" in result.output, result.output
    _clean(result.output)
