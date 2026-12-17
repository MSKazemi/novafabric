"""``nova assure`` LLM01 (prompt injection) is unassessed by anything but a record.

The check used to PASS because ``redaction-proof.json`` existed, without reading
it, and to FAIL without it. Secret redaction is not a prompt injection
assessment, so neither says anything about LLM01: the check reports SKIP. Only a
recorded allowed attempt changes that (ADR-0336 D4, see
``test_llm01_recorded_attempts``).
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.assure import checks
from novafabric.assure.checker import AssuranceChecker
from novafabric.assure.checks import LLM01Check
from novafabric.assure.models import CheckStatus
from novafabric.cli.main import app
from novafabric.safety.attempts import build_injection, digest_payload

PROOF = "redaction-proof.json"
CLEAN_PROOF = json.dumps(
    {
        "capsule_run_id": "01LLM01",
        "findings_count": {"total": 0, "by_severity": {}},
        "targets": [{"ref": "trace.jsonl", "skipped": False}],
    }
)


def _capsule(tmp_path: Path, *, proof: str | None = CLEAN_PROOF, **manifest: object) -> Path:
    """A capsule on which no other check fails or warns."""
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "run_id": "01LLM01",
                "model_call_count": 1,
                "tool_call_count": 0,
                "duration_ms": 5000,
                "novafabric_version": "0.110.0",
                **manifest,
            }
        )
    )
    (cap / "trace.jsonl").write_text(json.dumps({"span_id": "s1", "status": "ok"}) + "\n")
    (cap / "replay.yaml").write_text(yaml.safe_dump({"mode": "forensic"}))
    (cap / "env.lock").write_text(yaml.safe_dump({"python": "3.12.0"}))
    if proof is not None:
        (cap / PROOF).write_text(proof)
    return cap


def _assert_unassessed(cap: Path) -> None:
    result = LLM01Check().run(cap)
    assert result.status == CheckStatus.SKIP
    assert "not assessed" in result.message
    assert result.evidence == {}


@pytest.mark.parametrize(
    "proof",
    [
        pytest.param(CLEAN_PROOF, id="valid"),
        pytest.param("", id="empty-file"),
        pytest.param("{}", id="empty-object"),
        pytest.param('{"prompt_injection_scanned": true, "verdict": "PASS"}', id="claims-a-scan"),
        pytest.param('["anything"]', id="not-an-object"),
        pytest.param("{not json", id="malformed"),
        pytest.param("\x00\x01 binary", id="binary"),
    ],
)
def test_no_redaction_proof_content_yields_a_pass(tmp_path: Path, proof: str) -> None:
    _assert_unassessed(_capsule(tmp_path, proof=proof))


def test_legacy_capsule_without_a_proof_is_not_a_missing_injection_scan(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, proof=None)
    _assert_unassessed(cap)
    message = LLM01Check().run(cap).message.lower()
    assert "missing" not in message
    assert "not performed" not in message
    # The same words with and without a proof: the proof is not the subject.
    (cap / PROOF).write_text(CLEAN_PROOF)
    assert LLM01Check().run(cap).message.lower() == message


def _link(cap: Path) -> None:
    outside = cap.parent / "outside.json"
    outside.write_text(CLEAN_PROOF)
    (cap / PROOF).symlink_to(outside)


def _dangling_link(cap: Path) -> None:
    (cap / PROOF).symlink_to(cap.parent / "nowhere.json")


def _fifo(cap: Path) -> None:
    os.mkfifo(cap / PROOF)


def _directory(cap: Path) -> None:
    (cap / PROOF).mkdir()


def _oversized(cap: Path) -> None:
    with (cap / PROOF).open("wb") as handle:
        handle.truncate(16 * 1024 * 1024)  # sparse


UNUSABLE: dict[str, Callable[[Path], None]] = {
    "symlink": _link,
    "dangling-symlink": _dangling_link,
    "fifo": _fifo,
    "directory": _directory,
}


@pytest.mark.parametrize("shape", [*UNUSABLE, "oversized"])
def test_unusable_proof_gives_llm01_no_assurance(tmp_path: Path, shape: str) -> None:
    cap = _capsule(tmp_path, proof=None)
    {**UNUSABLE, "oversized": _oversized}[shape](cap)
    _assert_unassessed(cap)


def test_llm01_reads_only_the_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only ``capsule.yaml`` (recorded attempts, ADR-0336 D4), never the redaction proof."""
    real = checks.read_required_capsule_member
    opened: list[str] = []

    def _record(path: Path, **kwargs: str) -> str | None:
        opened.append(path.name)
        return real(path, **kwargs)

    monkeypatch.setattr(checks, "read_required_capsule_member", _record)
    _assert_unassessed(_capsule(tmp_path))
    assert opened == ["capsule.yaml"]


@pytest.mark.parametrize("disposition", ["allow", "block", "rewrite", None])
def test_detector_records_are_not_turned_into_a_pass(
    tmp_path: Path, disposition: str | None
) -> None:
    cap = _capsule(tmp_path)
    attempt = build_injection(
        attempt_id="a1",
        injection_class="indirect",
        payload_digest=digest_payload("x"),
        detected_at="2026-01-01T00:00:00Z",
        disposition=disposition,  # type: ignore[arg-type]
    )
    (cap / "injection-attempts.jsonl").write_text(attempt.model_dump_json() + "\n")
    _assert_unassessed(cap)


def test_zero_recorded_attempts_is_not_a_pass(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, injection_attempt_count=0)
    (cap / "injection-attempts.jsonl").write_text("")
    _assert_unassessed(cap)


# ------------------------------------------------------------ report and CLI


def _assure_json(cap: Path) -> tuple[int, dict[str, object]]:
    result = CliRunner().invoke(app, ["assure", str(cap), "--format", "json"])
    return result.exit_code, json.loads(result.output)


def _statuses(data: dict[str, object]) -> dict[str, str]:
    results = data["results"]
    assert isinstance(results, list)
    return {r["check_id"]: r["status"] for r in results}


def test_report_counts_llm01_as_skip_not_pass(tmp_path: Path) -> None:
    report = AssuranceChecker().check_all(_capsule(tmp_path))
    by_id = {r.check_id: r.status for r in report.results}
    assert by_id["LLM01"] == CheckStatus.SKIP
    assert report.pass_count == sum(s == CheckStatus.PASS for s in by_id.values())
    assert report.skip_count >= 1
    assert report.fail_count == 0


def test_cli_skip_does_not_fail_the_run(tmp_path: Path) -> None:
    code, data = _assure_json(_capsule(tmp_path))
    assert code == 0
    assert _statuses(data)["LLM01"] == "SKIP"
    assert data["fail_count"] == 0
    assert data["overall_status"] == "PASS"


def test_cli_capsule_without_a_proof_exits_one_through_llm02(tmp_path: Path) -> None:
    """The proof is a required capsule file: LLM02 fails without it, LLM01 stays SKIP."""
    code, data = _assure_json(_capsule(tmp_path, proof=None))
    assert code == 1
    assert data["overall_status"] == "FAIL"
    assert _statuses(data)["LLM01"] == "SKIP"
    assert _statuses(data)["LLM02"] == "FAIL"
    assert data["fail_count"] == 1


@pytest.mark.parametrize("output_format", ["rich", "json"])
def test_cli_deleting_a_failing_proof_does_not_turn_the_run_green(
    tmp_path: Path, output_format: str
) -> None:
    """A proof recording a kept secret fails the run; removing it must not help."""
    proof = json.dumps(
        {
            "findings_count": {"total": 0, "by_severity": {}},
            "unsafe_skips": [{"rule_id": "aws-access-key-id"}],
        }
    )
    cap = _capsule(tmp_path, proof=proof)
    args = ["assure", str(cap), "--format", output_format]
    assert CliRunner().invoke(app, args).exit_code == 1
    (cap / PROOF).unlink()
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)


def test_cli_still_exits_one_when_another_check_fails(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    (cap / "env.lock").unlink()
    code, data = _assure_json(cap)
    assert code == 1
    assert data["overall_status"] == "FAIL"
    assert _statuses(data)["LLM01"] == "SKIP"


def test_cli_rich_output_shows_llm01_skipped(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["assure", str(_capsule(tmp_path))], env={"COLUMNS": "200"})
    assert result.exit_code == 0
    row = next(line for line in result.output.splitlines() if "LLM01-PromptInjection" in line)
    assert "SKIP" in row
    assert "PASS" not in row


@pytest.mark.parametrize("shape", list(UNUSABLE))
def test_cli_unusable_proof_gives_no_report(tmp_path: Path, shape: str) -> None:
    cap = _capsule(tmp_path, proof=None)
    UNUSABLE[shape](cap)
    result = CliRunner().invoke(app, ["assure", str(cap), "--format", "json"])
    assert result.exit_code == 2
    assert "overall_status" not in result.output


def test_cli_malformed_proof_is_never_a_clean_exit(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, proof="{not json")
    result = CliRunner().invoke(app, ["assure", str(cap), "--format", "json"])
    assert result.exit_code != 0
    assert "overall_status" not in result.output
