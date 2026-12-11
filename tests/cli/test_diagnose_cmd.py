"""Tests for the `nova diagnose <run-id>` CLI (ADR-0084).

Covers:
- text output ranks the responsible step and prints its taxonomy label;
- --output json emits a parseable RunAttribution;
- unknown run id exits non-zero with a clear message.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
import yaml
from rich.console import Console
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _failed_capsule(capsule_dir: Path, run_id: str) -> Path:
    cap = capsule_dir / run_id
    cap.mkdir(parents=True, exist_ok=True)
    cap_yaml = {
        "run_id": run_id,
        "status": "failure",
        "trace_ref": "trace.jsonl",
        "tool_calls_ref": "tool-calls.jsonl",
        "error": {"type": "ToolError", "message": "tool failed"},
    }
    (cap / "capsule.yaml").write_text(yaml.dump(cap_yaml))
    (cap / "trace.jsonl").write_text(
        json.dumps(
            {
                "span_id": "s1",
                "name": "tool.call",
                "started_at": "2026-06-11T10:00:00.000Z",
                "status": "error",
                "error": "tool call refused",
            }
        )
        + "\n"
    )
    (cap / "tool-calls.jsonl").write_text(
        json.dumps(
            {
                "span_id": "s1",
                "tool_name": "http_post",
                "status": "error",
                "started_at": "2026-06-11T10:00:00.000Z",
            }
        )
        + "\n"
    )
    return cap


class TestDiagnoseCmd:
    def test_text_output_ranks_responsible_step(self, tmp_path: Path) -> None:
        _failed_capsule(tmp_path, "run-1")
        result = runner.invoke(
            app, ["diagnose", "run-1", "--capsule-dir", str(tmp_path)]
        )
        assert result.exit_code == 0, result.output
        assert "ACTION" in result.output
        assert "s1" in result.output

    def test_json_output_is_parseable(self, tmp_path: Path) -> None:
        _failed_capsule(tmp_path, "run-2")
        result = runner.invoke(
            app,
            ["diagnose", "run-2", "--capsule-dir", str(tmp_path), "--output", "json"],
        )
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["run_id"] == "run-2"
        assert payload["taxonomy"] == "ACTION"
        assert payload["responsible"]["step_id"] == "s1"
        assert isinstance(payload["ranked"], list)

    def test_unknown_run_exits_nonzero(self, tmp_path: Path) -> None:
        result = runner.invoke(
            app, ["diagnose", "does-not-exist", "--capsule-dir", str(tmp_path)]
        )
        assert result.exit_code != 0
        assert "does-not-exist" in result.output


def _markup_capsule(capsule_dir: Path, run_id: str, *, name: str, manifest_run_id: str) -> None:
    """A failed capsule whose step name and manifest run id are Rich markup."""
    cap = capsule_dir / run_id
    cap.mkdir(parents=True, exist_ok=True)
    (cap / "capsule.yaml").write_text(
        yaml.dump(
            {
                "run_id": manifest_run_id,
                "status": "failure",
                "trace_ref": "trace.jsonl",
            }
        )
    )
    (cap / "trace.jsonl").write_text(
        json.dumps(
            {
                "span_id": "s1",
                "name": name,
                "started_at": "2026-06-11T10:00:00.000Z",
                "status": "error",
                "error": "tool call refused",
            }
        )
        + "\n"
    )


class TestDiagnoseCapsuleValuesAreLiteral:
    """Capsule values are printed as text, never parsed as Rich markup."""

    def test_unbalanced_closing_tag_in_step_name_does_not_crash(
        self, tmp_path: Path
    ) -> None:
        # Unescaped, "[/red]" raised rich.errors.MarkupError: a traceback.
        _markup_capsule(tmp_path, "run-m1", name="[/red]", manifest_run_id="run-m1")
        result = runner.invoke(app, ["diagnose", "run-m1", "--capsule-dir", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert result.exception is None
        assert "[/red]" in result.output

    def test_markup_in_run_id_and_step_name_is_printed_verbatim(
        self, tmp_path: Path
    ) -> None:
        _markup_capsule(
            tmp_path,
            "run-m2",
            name="[bold]x[/bold]",
            manifest_run_id="[green]ok[/green]",
        )
        result = runner.invoke(app, ["diagnose", "run-m2", "--capsule-dir", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert "[bold]x[/bold]" in result.output
        assert "[green]ok[/green]" in result.output

    def test_markup_in_unknown_run_id_argument_is_printed_verbatim(
        self, tmp_path: Path
    ) -> None:
        result = runner.invoke(app, ["diagnose", "[/red]", "--capsule-dir", str(tmp_path)])
        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit)
        assert "[/red]" in result.output

    def test_plain_values_are_unchanged(self, tmp_path: Path) -> None:
        _markup_capsule(tmp_path, "run-m3", name="tool.call", manifest_run_id="run-m3")
        result = runner.invoke(app, ["diagnose", "run-m3", "--capsule-dir", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert "tool.call" in result.output
        assert "\\[" not in result.output


class TestDiagnoseVerdictBlocksAreLiteral:
    """The --intervene / --search-root-cause blocks escape capsule values too."""

    def _capture(self, monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
        import novafabric.cli.diagnose as mod

        buf = io.StringIO()
        monkeypatch.setattr(mod, "console", Console(file=buf, width=200))
        return buf

    def test_verification_block_prints_markup_verbatim(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.cli.diagnose import _print_verification
        from novafabric.diagnose.verify import HypothesisVerification, Verdict

        buf = self._capture(monkeypatch)
        _print_verification(
            HypothesisVerification(
                verdict=Verdict.INCONCLUSIVE,
                reason="intervention replay failed: [/bad]",
                hypothesis={"step_id": "[/x]", "name": "[link=https://e.example]n[/link]",
                            "taxonomy": "ACTION"},
                intervention=None,
                original_outcome={"status": "[green]success[/green]"},
                counterfactual_outcome=None,
                intervened_capsule=None,
            )
        )
        out = buf.getvalue()
        assert "[/bad]" in out
        assert "[/x]" in out
        assert "[link=https://e.example]n[/link]" in out
        assert "[green]success[/green]" in out
        assert "INCONCLUSIVE" in out

    def test_root_cause_block_prints_markup_verbatim(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.cli.diagnose import _print_root_cause_search
        from novafabric.diagnose.attribution import AgentErrorTaxonomy
        from novafabric.diagnose.verify import RootCauseAttempt, RootCauseSearch, Verdict

        buf = self._capture(monkeypatch)
        _print_root_cause_search(
            RootCauseSearch(
                run_id="r",
                status="failure",
                confirmed=None,
                attempts=[
                    RootCauseAttempt(
                        step_id="[/s]",
                        name="[bold]n[/bold]",
                        kind="model",
                        taxonomy=AgentErrorTaxonomy.ACTION,
                        verdict=Verdict.REFUTED,
                        reason="r",
                    )
                ],
                note="[/note]",
            )
        )
        out = buf.getvalue()
        assert "[/s]" in out
        assert "[bold]n[/bold]" in out
        assert "[/note]" in out
        assert "REFUTED" in out
