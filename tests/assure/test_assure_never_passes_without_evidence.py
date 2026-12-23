"""``nova assure`` never reports PASS on missing, invalid or unrelated evidence.

A check passes only on what it read and could use. Anything else is SKIP (not
assessed), FAIL (a required file is missing or is not this run's), or, for a file
that cannot be parsed, no report at all and exit 2.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.assure.checker import AssuranceChecker
from novafabric.assure.checks import ALL_CHECKS
from novafabric.capture.hooks._otel_genai import extract_request_attributes
from novafabric.cli.main import app
from novafabric.safety.attempts import build_injection, build_jailbreak, digest_payload
from novafabric.safety.decisions import attach_facet, build_facet

RUN = "01ASSURERUN"
GOLDEN = Path(__file__).parents[1] / "fixtures" / "golden-capsule" / "v0.109.0-evidence-lab"
CHECKS = {check.check_id: check for check in ALL_CHECKS}


TARGET = {"ref": "trace.jsonl", "skipped": False}


def _proof(**override: Any) -> str:
    proof: dict[str, Any] = {
        "capsule_run_id": RUN,
        "findings_count": {"total": 0, "by_severity": {}},
        "findings": [],
        "targets": [TARGET],
    }
    proof.update(override)
    return json.dumps(proof)


def _manifest(**override: Any) -> str:
    manifest: dict[str, Any] = {
        "run_id": RUN,
        "novafabric_version": "0.110.0",
        "duration_ms": 10,
        "model_call_count": 1,
        "tool_call_count": 1,
    }
    manifest.update(override)
    return yaml.safe_dump({k: v for k, v in manifest.items() if v is not None})


CALL = {
    "model_call_id": "m1",
    "gen_ai.usage.input_tokens": 3,
    "gen_ai.request.messages": [{"role": "system", "content": "s" * 60}],
    "gen_ai.response.choices": [{"message": {"role": "assistant", "content": "ok"}}],
}


#: LLM01, LLM08 and LLM09 are never assessed from a complete capsule (ADR-0336 D1).
ASSESSED_BASELINE = ["SKIP"] + ["PASS"] * 6 + ["SKIP", "SKIP", "PASS"]


def _capsule(tmp_path: Path, **files: str | None) -> Path:
    """A capsule every assessed check passes; ``files`` replaces or (None) removes."""
    content: dict[str, str | None] = {
        "capsule.yaml": _manifest(),
        "redaction-proof.json": _proof(),
        "env.lock": "mode: deterministic\n",
        "replay.yaml": "mode: forensic\n",
        "trace.jsonl": json.dumps({"span_id": "s1", "status": "ok"}) + "\n",
        "model-calls.jsonl": json.dumps(CALL) + "\n",
        "tool-calls.jsonl": json.dumps({"tool_call_id": "t1"}) + "\n",
    }
    content.update({name.replace("__", ".").replace("_", "-"): body for name, body in files.items()})
    cap = tmp_path / "cap"
    cap.mkdir()
    for name, body in content.items():
        if body is not None:
            (cap / name).write_text(body)
    return cap


def _status(cap: Path, check_id: str) -> str:
    return CHECKS[check_id].run(cap).status.value


def _assure(cap: Path) -> Any:
    return CliRunner().invoke(app, ["assure", str(cap), "--format", "json"])


def test_the_baseline_capsule_passes_everything_it_assesses(tmp_path: Path) -> None:
    report = AssuranceChecker().check_all(_capsule(tmp_path))
    assert [r.status.value for r in report.results] == ASSESSED_BASELINE
    assert report.not_assessed == ["LLM01", "LLM08", "LLM09"]


def test_an_empty_directory_gets_no_pass_at_all(tmp_path: Path) -> None:
    cap = tmp_path / "empty"
    cap.mkdir()
    result = _assure(cap)
    assert result.exit_code == 1
    report = json.loads(result.stdout)
    assert report["pass_count"] == 0
    assert report["overall_status"] == "FAIL"


@pytest.mark.parametrize(
    "proof",
    [
        "[]",
        "{}",
        _proof(findings_count={}),
        _proof(findings_count={"total": -1}),
        _proof(findings_count={"total": False}),
        _proof(findings_count={"total": "0"}),
        _proof(unsafe_skips=5),
        _proof(capsule_run_id=None),
        _proof(capsule_run_id="01SOMEOTHERRUN"),
        _proof(findings=[{"rule_id": "aws-access-key"}]),
        _proof(findings="none"),
        _proof(findings_count={"total": 0, "by_severity": {"critical": 3}}),
        _proof(targets=None),
        _proof(targets=[]),
        _proof(targets=[TARGET, {"ref": "tool-calls.jsonl", "skipped": True}]),
        _proof(targets=["trace.jsonl"]),
    ],
    ids=[
        "not-an-object",
        "empty",
        "no-total",
        "negative",
        "boolean",
        "string",
        "unsafe-skips-not-a-list",
        "unbound",
        "another-run",
        "zero-total-with-findings",
        "findings-not-a-list",
        "zero-total-with-severities",
        "no-targets",
        "nothing-scanned",
        "a-file-not-scanned",
        "targets-not-records",
    ],
)
def test_an_unusable_or_unrelated_proof_is_no_better_than_none(
    tmp_path: Path, proof: str
) -> None:
    cap = _capsule(tmp_path, redaction_proof__json=proof)
    assert _status(cap, "LLM02") == "FAIL"
    assert _assure(cap).exit_code == 1


def test_a_proof_cannot_be_bound_without_a_run_id(tmp_path: Path) -> None:
    assert _status(_capsule(tmp_path, capsule__yaml=_manifest(run_id=None)), "LLM02") == "FAIL"


@pytest.mark.parametrize("value", [None, -3, "1", True, 1.5])
@pytest.mark.parametrize(
    ("check_id", "field"),
    [("LLM05", "tool_call_count"), ("LLM06", "tool_call_count"), ("LLM06", "model_call_count")],
)
def test_a_missing_or_invalid_count_is_not_assessed(
    tmp_path: Path, check_id: str, field: str, value: Any
) -> None:
    cap = _capsule(tmp_path, capsule__yaml=_manifest(**{field: value}))
    assert _status(cap, check_id) == "SKIP"


@pytest.mark.parametrize("value", [None, -5, "10", True])
def test_a_missing_or_invalid_duration_is_not_assessed(tmp_path: Path, value: Any) -> None:
    cap = _capsule(tmp_path, capsule__yaml=_manifest(duration_ms=value))
    assert _status(cap, "LLM10") == "SKIP"


@pytest.mark.parametrize("body", ["", "- a list\n", "just text\n"])
@pytest.mark.parametrize(("check_id", "name"), [("LLM03", "env__lock"), ("LLM08", "replay__yaml")])
def test_an_empty_or_shapeless_required_file_fails(
    tmp_path: Path, check_id: str, name: str, body: str
) -> None:
    assert _status(_capsule(tmp_path, **{name: body}), check_id) == "FAIL"


def test_a_call_without_a_token_count_is_not_assessed(tmp_path: Path) -> None:
    bare = {k: v for k, v in CALL.items() if k != "gen_ai.usage.input_tokens"}
    cap = _capsule(tmp_path, model_calls__jsonl=json.dumps(CALL) + "\n" + json.dumps(bare) + "\n")
    assert _status(cap, "LLM04") == "SKIP"


@pytest.mark.parametrize("junk", ["{torn", "[1, 2]", '"a string"'])
@pytest.mark.parametrize(
    ("check_id", "name", "good"),
    [
        ("LLM04", "model_calls__jsonl", CALL),
        ("LLM07", "model_calls__jsonl", CALL),
        ("LLM05", "tool_calls__jsonl", {"tool_call_id": "t1"}),
        ("LLM09", "trace__jsonl", {"span_id": "s1", "status": "ok"}),
    ],
)
def test_a_stream_with_an_unreadable_record_cannot_pass(
    tmp_path: Path, check_id: str, name: str, good: dict[str, Any], junk: str
) -> None:
    cap = _capsule(tmp_path, **{name: json.dumps(good) + "\n" + junk + "\n"})
    assert _status(cap, check_id) == "SKIP"


def test_a_finding_still_fails_beside_an_unreadable_record(tmp_path: Path) -> None:
    echo = dict(CALL)
    echo["gen_ai.response.choices"] = [{"message": {"role": "assistant", "content": "s" * 60}}]
    cap = _capsule(tmp_path, model_calls__jsonl=json.dumps(echo) + "\n{torn\n")
    assert _status(cap, "LLM07") == "FAIL"


@pytest.mark.parametrize("record", ["{}", '{"span_id": true}', '{"span_id": ""}'])
def test_trace_records_that_are_not_spans_do_not_count(tmp_path: Path, record: str) -> None:
    assert _status(_capsule(tmp_path, trace__jsonl=record + "\n"), "LLM09") == "FAIL"


def test_an_empty_tool_stream_does_not_back_a_recorded_call(tmp_path: Path) -> None:
    assert _status(_capsule(tmp_path, tool_calls__jsonl=""), "LLM05") == "FAIL"


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("redaction_proof__json", "{oops"),
        ("capsule__yaml", "a: [\n"),
        ("replay__yaml", "a: [\n"),
        ("env__lock", "a: [\n"),
    ],
)
def test_a_file_that_cannot_be_parsed_gives_no_report(
    tmp_path: Path, name: str, body: str
) -> None:
    result = _assure(_capsule(tmp_path, **{name: body}))
    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)
    assert result.stdout == ""
    assert "error:" in result.stderr


def test_recorded_allowed_attempts_fail_llm01(tmp_path: Path) -> None:
    allowed = {"payload_digest": digest_payload("x"), "detected_at": "2026-10-24T00:00:00Z"}
    facet = build_facet(
        [],
        injection=[
            build_injection(
                attempt_id="a1", injection_class="indirect", disposition="allow", **allowed
            )
        ],
        jailbreak=[
            build_jailbreak(attempt_id="a2", verdict="confirmed", disposition="allow", **allowed)
        ],
    )
    manifest = attach_facet(yaml.safe_load(_manifest()), facet)
    assert manifest["facets"]["safety"]["injection"]
    cap = _capsule(tmp_path, capsule__yaml=yaml.safe_dump(manifest))
    assert _status(cap, "LLM01") == "FAIL"


def test_the_text_report_names_what_was_not_assessed(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["assure", str(_capsule(tmp_path))])
    assert result.exit_code == 0
    assert "Not assessed: LLM01" in result.stdout
    assert "nova assure pins no signer" in result.stdout


@pytest.mark.parametrize("variant", ["corrected", "unsafe"])
def test_capsules_written_by_a_release_keep_their_verdicts(variant: str) -> None:
    report = AssuranceChecker().check_all(GOLDEN / variant)
    assert [r.status.value for r in report.results] == ASSESSED_BASELINE


# ----------------------------------------------------- values a writer fills in
# when it observed nothing


def _jsonl(*records: Any) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


def test_the_wire_hook_placeholders_are_not_evidence(tmp_path: Path) -> None:
    """No response parsed: the record holds ``choices: []`` and 0 tokens."""
    record = extract_request_attributes(
        {"model": "m", "messages": [{"role": "system", "content": "s" * 60}]}
    )
    cap = _capsule(tmp_path, model_calls__jsonl=_jsonl({"model_call_id": "m1", **record}))
    assert _status(cap, "LLM04") == "SKIP"
    assert _status(cap, "LLM07") == "SKIP"


@pytest.mark.parametrize(
    "choices",
    [None, [], "garbage", 5, [{}], [{"message": {"role": "assistant", "content": ""}}]],
)
def test_a_call_with_no_recorded_reply_was_not_compared(tmp_path: Path, choices: Any) -> None:
    silent = {**CALL, "model_call_id": "m2", "gen_ai.response.choices": choices}
    cap = _capsule(tmp_path, model_calls__jsonl=_jsonl(CALL, silent))
    assert _status(cap, "LLM07") == "SKIP"


def test_a_tool_call_reply_is_a_recorded_reply(tmp_path: Path) -> None:
    reply = {"message": {"role": "assistant", "content": None, "tool_calls": [{"id": "t1"}]}}
    call = {**CALL, "gen_ai.response.choices": [reply]}
    assert _status(_capsule(tmp_path, model_calls__jsonl=_jsonl(call)), "LLM07") == "PASS"


@pytest.mark.parametrize(
    "records",
    [
        "{}\n",
        _jsonl({"tool_call_id": "t1"}),
        _jsonl({"tool_call_id": ""}, {}),
        _jsonl({"tool_call_id": "t1"}, {"tool_call_id": "t1"}),
    ],
)
def test_fewer_tool_records_than_recorded_calls_fail(tmp_path: Path, records: str) -> None:
    cap = _capsule(
        tmp_path, capsule__yaml=_manifest(tool_call_count=2), tool_calls__jsonl=records
    )
    assert _status(cap, "LLM05") == "FAIL"


def test_every_recorded_call_under_its_own_id_passes(tmp_path: Path) -> None:
    records = _jsonl({"tool_call_id": "t1"}, {"tool_call_id": "t2"})
    cap = _capsule(
        tmp_path, capsule__yaml=_manifest(tool_call_count=2), tool_calls__jsonl=records
    )
    assert _status(cap, "LLM05") == "PASS"


def test_a_repeated_tool_call_id_cannot_pass(tmp_path: Path) -> None:
    """A ``tool_call_id`` is unique within a capsule (tool-call schema), so records that
    share one cannot be counted against ``tool_call_count``, even when enough ids differ."""
    records = _jsonl({"tool_call_id": "t1"}, {"tool_call_id": "t2"}, {"tool_call_id": "t1"})
    cap = _capsule(
        tmp_path, capsule__yaml=_manifest(tool_call_count=2), tool_calls__jsonl=records
    )
    result = _assure(cap)
    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)
    llm05 = next(r for r in report["results"] if r["check_id"] == "LLM05")
    assert llm05["status"] == "FAIL"
    assert "1 tool_call_id(s) more than once" in llm05["message"]
    # Nothing is shown to be missing: the records contradict each other.
    assert report["completeness"] == "unknown"


@pytest.mark.parametrize("records", [_jsonl({"tool_call_id": "t1"}), "{torn\n"])
def test_tool_records_that_contradict_a_zero_count_cannot_pass(
    tmp_path: Path, records: str
) -> None:
    cap = _capsule(
        tmp_path, capsule__yaml=_manifest(tool_call_count=0), tool_calls__jsonl=records
    )
    assert _status(cap, "LLM05") == "SKIP"


@pytest.mark.parametrize(("run_id", "bound_to"), [(True, 1), (1, 1.0), (1, 1), ({"a": 1}, {"a": 1})])
def test_only_a_string_run_id_binds_a_proof(tmp_path: Path, run_id: Any, bound_to: Any) -> None:
    cap = _capsule(
        tmp_path,
        capsule__yaml=_manifest(run_id=run_id),
        redaction_proof__json=_proof(capsule_run_id=bound_to),
    )
    assert _status(cap, "LLM02") == "FAIL"


# --------------------------------------------- hostile values: never a traceback

HUGE = "1" * 5000


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("capsule__yaml", "d: 2026-13-45\n"),
        ("capsule__yaml", "a: !!int abc\n"),
        ("env__lock", "a: !!bool abc\n"),
        ("replay__yaml", "a: !!timestamp abc\n"),
        ("capsule__yaml", f"duration_ms: {HUGE}\n"),
        ("redaction_proof__json", f'{{"findings_count": {{"total": {HUGE}}}}}'),
    ],
)
def test_a_value_the_parser_rejects_gives_no_report(
    tmp_path: Path, name: str, body: str
) -> None:
    result = _assure(_capsule(tmp_path, **{name: body}))
    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)


@pytest.mark.parametrize(
    "files",
    [
        {"capsule__yaml": _manifest(tool_call_count=10**400)},
        {"capsule__yaml": _manifest(model_call_count=10**400)},
        {"capsule__yaml": _manifest(duration_ms=10**400)},
        {"capsule__yaml": _manifest() + 'novafabric_version: "\\ud800"\n'},
        {
            "redaction_proof__json": '{"findings_count": {"total": 1, "by_severity": '
            + '{"a": ' * 400
            + "1"
            + "}" * 400
            + "}, "
            + f'"capsule_run_id": "{RUN}"}}'
        },
        {"model_calls__jsonl": f'{{"gen_ai.usage.input_tokens": {HUGE}}}\n'},
        {"model_calls__jsonl": _jsonl({**CALL, "gen_ai.usage.input_tokens": 10**4000})},
        {"model_calls__jsonl": _jsonl({**CALL, "gen_ai.request.messages": 5})},
        {"model_calls__jsonl": _jsonl({**CALL, "gen_ai.response.choices": 5})},
        {"replay__yaml": "mode: !!binary /w==\n"},
        {"replay__yaml": 'mode: "[/]"\n'},
        {"capsule__yaml": _manifest(run_id="[/x]")},
        {"capsule__yaml": _manifest() + "novafabric_version: !!binary /w==\n"},
    ],
)
@pytest.mark.parametrize("fmt", ["json", "rich"])
def test_a_hostile_value_never_raises(tmp_path: Path, files: dict[str, str], fmt: str) -> None:
    cap = _capsule(tmp_path, **files)
    result = CliRunner().invoke(app, ["assure", str(cap), "--format", fmt])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code in (0, 1)


@pytest.mark.parametrize(
    "files",
    [
        {"replay__yaml": "mode: &a [*a]\n"},
        {"capsule__yaml": _manifest(tool_call_count=60) + "mutating_tool_count: &m [*m]\n"},
    ],
)
def test_a_recursive_alias_makes_the_file_unusable(
    tmp_path: Path, files: dict[str, str]
) -> None:
    result = CliRunner().invoke(app, ["assure", str(_capsule(tmp_path, **files))])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2
    assert "YAML document refused" in " ".join(result.output.split())


@pytest.mark.parametrize("value", [float("inf"), 10**400])
def test_an_unbounded_duration_still_fails(tmp_path: Path, value: float) -> None:
    cap = _capsule(tmp_path, capsule__yaml=_manifest(duration_ms=value))
    assert _status(cap, "LLM10") == "FAIL"


@pytest.mark.parametrize("manifest_count", [0, 1])
def test_llm06_skips_when_the_tool_stream_holds_more_calls_than_the_manifest(
    tmp_path: Path, manifest_count: int
) -> None:
    # The ratio is computed from the manifest; an understated count passed it.
    records = "".join(json.dumps({"tool_call_id": f"t{i}"}) + "\n" for i in range(12))
    cap = _capsule(
        tmp_path,
        capsule__yaml=_manifest(tool_call_count=manifest_count),
        tool_calls__jsonl=records,
    )
    assert _status(cap, "LLM06") == "SKIP"


def test_llm06_skips_when_an_uncounted_tool_stream_cannot_be_read(tmp_path: Path) -> None:
    cap = _capsule(
        tmp_path, capsule__yaml=_manifest(tool_call_count=0), tool_calls__jsonl="not json\n"
    )
    assert _status(cap, "LLM06") == "SKIP"


def test_llm06_passes_a_tool_stream_that_matches_the_manifest(tmp_path: Path) -> None:
    assert _status(_capsule(tmp_path), "LLM06") == "PASS"
